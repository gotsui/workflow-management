import hmac
import json
import os
import re
from types import SimpleNamespace
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import models, transaction
from django.http import HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .forms import (
    ProcessTemplateForm,
    ProcessTemplatePhaseFormSet,
    ProcessTemplatePhaseOutputForm,
    ProcessTemplatePhaseOutputFormSet,
    StageArtifactForm,
    TicketAssigneesForm,
    TicketCreateForm,
    TicketReviewersForm,
    UpstreamRepositoryForm,
)
from .models import (
    ApprovalApplication,
    ApprovalHistory,
    UpdateHistory,
    ProcessTemplate,
    ProcessTemplatePhase,
    ProcessTemplatePhaseOutput,
    StageArtifact,
    Ticket,
    TicketOutput,
    UpstreamRepository,
)
from .tasks import (
    enqueue_create_upstream_mr,
    enqueue_dev_clones,
    enqueue_gitlab_fork,
    enqueue_merge_and_build_fork_main,
)


TICKET_PATH_RE = re.compile(r"^ticket-(\d+)$")

# 管理者チェック用デコレータ
staff_required = user_passes_test(lambda u: u.is_staff)


def _get_open_chain_cycle(ticket: Ticket) -> int:
    chain = (
        ApprovalApplication.objects.filter(stage=ticket, chain_status="open")
        .order_by("-chain_cycle")
        .first()
    )
    if chain:
        return chain.chain_cycle
    latest_cycle = ApprovalApplication.objects.filter(stage=ticket).aggregate(
        models.Max("chain_cycle")
    )["chain_cycle__max"] or 0
    return latest_cycle + 1


def _snapshot_application(ticket: Ticket) -> list[dict]:
    root = ticket.root_ticket
    snapshots = []
    stage = ticket
    for artifact in stage.stage_artifacts.all():
        snapshots.append({
            "kind": (
                "document"
                if artifact.output_type.startswith("document")
                or artifact.output_type.startswith("test_report")
                else "evidence"
                if artifact.output_type.startswith("evidence")
                else "build"
                if artifact.output_type.startswith("build")
                else "mr"
                if artifact.output_type.startswith("mr") or "mr_" in artifact.output_type
                else "code"
            ),
            "output_type": artifact.output_type,
            "reference": artifact.mr_url or artifact.artifact_uri,
            "version_id": artifact.version_id,
            "content_hash": artifact.content_hash or artifact.artifact_hash,
            "commit_sha": artifact.commit_sha,
            "artifact_id": (
                str(artifact.pipeline_id)
                if artifact.pipeline_id
                else artifact.alfresco_node_id
            ),
            "artifact_uri": artifact.artifact_uri,
            "artifact_hash": artifact.artifact_hash,
            "pipeline_id": artifact.pipeline_id,
            "mr_iid": artifact.mr_iid,
            "mr_url": artifact.mr_url,
            "parsed_metadata": artifact.metadata,
        })
    if root.base_commit_sha:
        snapshots.append({
            "kind": "code",
            "output_type": "source_code",
            "commit_sha": root.base_commit_sha,
        })
    elif not root.outputs.exists():
        snapshots.append({
            "kind": "code",
            "reference": "commit-sha-not-recorded",
        })
    for output in root.outputs.all():
        kind = "build" if output.pipeline_id or output.artifact_url else "code"
        snapshots.append({
            "kind": kind,
            "output_type": (
                "build_artifact"
                if kind == "build"
                else "upstream_mr" if output.stage == "upstream_develop"
                else "mr_develop_to_main"
            ),
            "reference": output.mr_url,
            "commit_sha": output.head_commit_sha,
            "pipeline_id": output.pipeline_id,
            "artifact_id": str(output.pipeline_id) if output.pipeline_id else "",
            "artifact_uri": output.artifact_url,
            "content_hash": output.artifact_url,
            "mr_iid": output.mr_iid,
            "mr_url": output.mr_url,
            "parsed_metadata": {
                "stage": output.stage,
                "mr_iid": output.mr_iid,
                "output_status": output.status,
            },
        })
    return snapshots


@login_required
def ticket_list_view(request):
    tickets = (
        Ticket.objects.filter(parent__isnull=True)
        .select_related("reporter", "upstream_repo", "template")
        .prefetch_related("assignees", "outputs")
        .all()
    )
    return render(request, "tickets/list.html", {"tickets": tickets})


@login_required
@staff_required
@transaction.atomic
def ticket_create_view(request):
    User = get_user_model()
    users = list(User.objects.filter(is_active=True).order_by("username"))
    templates = list(ProcessTemplate.objects.prefetch_related("phases").all())

    # テンプレート別の工程定義（HTML描画＆JS切り替え用）
    template_phases_map = {
        tpl.id: [
            {
                "id": p.id,
                "order": p.order,
                "name": p.get_phase_type_display(),
            }
            for p in tpl.phases.all()
        ]
        for tpl in templates
    }

    if request.method == "POST":
        form = TicketCreateForm(request.POST)
        if form.is_valid():
            ticket = form.save(commit=False)
            ticket.ticket_type = "project"
            ticket.reporter = request.user
            ticket.save()
            form.save_m2m()

            selected_tpl = ticket.template
            if selected_tpl:
                all_phase_assignees = set(ticket.assignees.all())
                all_phase_reviewers = set(ticket.reviewers.all())

                for idx, tpl_phase in enumerate(selected_tpl.phases.all()):
                    prefix = f"phase_{tpl_phase.id}_"
                    assignee_id = request.POST.get(f"{prefix}assignee") or None
                    reviewer_id = request.POST.get(f"{prefix}reviewer") or None
                    phase_due = request.POST.get(f"{prefix}due_date") or None

                    child = Ticket.objects.create(
                        ticket_type="phase",
                        parent=ticket,
                        template=selected_tpl,
                        template_phase=tpl_phase,
                        title=f"[{tpl_phase.get_phase_type_display()}] {ticket.title}",
                        due_date=phase_due,
                        status="in_progress" if idx == 0 else "not_started",
                        reporter=request.user,
                    )
                    if assignee_id:
                        u_ass = User.objects.filter(pk=assignee_id).first()
                        if u_ass:
                            child.assignees.add(u_ass)
                            all_phase_assignees.add(u_ass)
                    if reviewer_id:
                        u_rev = User.objects.filter(pk=reviewer_id).first()
                        if u_rev:
                            child.reviewers.add(u_rev)
                            all_phase_reviewers.add(u_rev)

                # 各工程の担当者・確認者を親案件にも集約（dev-server clone＆確認者権限に連動）
                if all_phase_assignees:
                    ticket.assignees.set(all_phase_assignees)
                if all_phase_reviewers:
                    ticket.reviewers.set(all_phase_reviewers)

            enqueue_gitlab_fork(ticket)
            return redirect("tickets:detail", ticket_id=ticket.id)
    else:
        form = TicketCreateForm()

    return render(
        request,
        "tickets/create.html",
        {
            "form": form,
            "templates": templates,
            "template_phases_map": template_phases_map,
            "users": users,
        },
    )


@login_required
def ticket_detail_view(request, ticket_id: int):
    ticket = get_object_or_404(
        Ticket.objects.select_related(
            "reporter", "upstream_repo", "template", "template_phase", "parent"
        ).prefetch_related(
            "assignees",
            "reviewers",
            "outputs",
        ),
        pk=ticket_id,
    )
    if ticket.ticket_type != "project":
        return redirect("tickets:detail", ticket_id=ticket.root_ticket.id)
    submitted_artifact_form = None
    if request.method == "POST" and request.POST.get("action") == "register_stage_artifact":
        phase_ticket_id = request.POST.get("phase_ticket_id")
        phase_ticket = get_object_or_404(
            Ticket,
            pk=phase_ticket_id,
            parent=ticket,
            ticket_type="phase",
            status__in=("in_progress", "rejected"),
        )
        if not (
            request.user.is_staff
            or phase_ticket.assignees.filter(pk=request.user.pk).exists()
            or ticket.assignees.filter(pk=request.user.pk).exists()
        ):
            return HttpResponseForbidden("この工程のOutput登録権限がありません。")
        available_output_types = set(
            phase_ticket.template_phase.output_definitions.values_list(
                "output_type", flat=True
            )
            if phase_ticket.template_phase
            else []
        )
        output_choices = [
            choice
            for choice in StageArtifactForm().fields["output_type"].choices
            if choice[0] in available_output_types
        ]
        submitted_artifact_form = StageArtifactForm(
            request.POST,
            prefix=f"artifact_{phase_ticket.id}",
            output_choices=output_choices or None,
        )
        if submitted_artifact_form.is_valid():
            values = submitted_artifact_form.cleaned_data
            output_definition = (
                phase_ticket.template_phase.output_definitions.filter(
                    output_type=values["output_type"]
                ).first()
                if phase_ticket.template_phase
                else None
            )
            candidate = StageArtifact(
                stage=phase_ticket,
                **values,
            )
            artifact_status = (
                "ready"
                if candidate.is_complete(
                    output_definition.validation_rule if output_definition else None
                )
                else "draft"
            )
            StageArtifact.objects.update_or_create(
                stage=phase_ticket,
                output_type=values["output_type"],
                defaults={
                    **values,
                    "stage": phase_ticket,
                    "updated_by": request.user,
                    "status": artifact_status,
                },
            )
            return redirect("tickets:detail", ticket_id=ticket.id)
    assignees_form = TicketAssigneesForm(instance=ticket)
    reviewers_form = TicketReviewersForm(instance=ticket)
    submitted_phase_assignee_form = None
    submitted_phase_ticket_id = None
    if request.method == "POST" and request.user.is_staff:
        action = request.POST.get("action")
        if action == "update_assignees":
            before_usernames = set(ticket.assignees.values_list("username", flat=True))
            assignees_form = TicketAssigneesForm(request.POST, instance=ticket)
            if assignees_form.is_valid():
                ticket = assignees_form.save()
                after_usernames = set(ticket.assignees.values_list("username", flat=True))
                enqueue_dev_clones(ticket, sorted(after_usernames - before_usernames))
                return redirect("tickets:detail", ticket_id=ticket.id)
        elif action == "update_reviewers":
            reviewers_form = TicketReviewersForm(request.POST, instance=ticket)
            if reviewers_form.is_valid():
                reviewers_form.save()
                return redirect("tickets:detail", ticket_id=ticket.id)
        elif action == "update_phase_assignees":
            phase_ticket = get_object_or_404(
                Ticket,
                pk=request.POST.get("phase_ticket_id"),
                parent=ticket,
                ticket_type="phase",
            )
            phase_assignees_form = TicketAssigneesForm(
                request.POST,
                instance=phase_ticket,
            )
            if phase_assignees_form.is_valid():
                previous_assignee_ids = set(
                    phase_ticket.assignees.values_list("id", flat=True)
                )
                with transaction.atomic():
                    phase_ticket = phase_assignees_form.save()
                    added_assignees = list(
                        phase_ticket.assignees.exclude(
                            id__in=previous_assignee_ids
                        )
                    )
                    if added_assignees:
                        existing_project_assignee_ids = set(
                            ticket.assignees.values_list("id", flat=True)
                        )
                        ticket.assignees.add(*added_assignees)
                        new_project_assignees = [
                            user
                            for user in added_assignees
                            if user.id not in existing_project_assignee_ids
                        ]
                        enqueue_dev_clones(
                            ticket,
                            sorted(user.username for user in new_project_assignees),
                        )
                return redirect("tickets:detail", ticket_id=ticket.id)
            submitted_phase_assignee_form = phase_assignees_form
            submitted_phase_ticket_id = phase_ticket.id
    elif request.method == "POST" and request.POST.get("action") == "update_phase_assignees":
        return HttpResponseForbidden("工程担当者の変更は管理者のみ実行できます。")
    outputs = ticket.outputs.order_by("id")
    is_reviewer = ticket.reviewers.filter(pk=request.user.pk).exists()

    # 子工程チケット（order順）
    phase_tickets = (
        ticket.children.filter(ticket_type="phase")
        .select_related("template_phase")
        .prefetch_related("template_phase__reject_to_phases")
        .prefetch_related("assignees", "reviewers", "children")
        .order_by("template_phase__order", "id")
    )
    active_phases = [
        phase
        for phase in phase_tickets
        if phase.status in ("in_progress", "pending_approval", "rejected")
    ]
    current_phase = active_phases[0] if len(active_phases) == 1 else None
    return_targets = (
        list(current_phase.template_phase.reject_to_phases.order_by("order"))
        if current_phase and current_phase.template_phase
        else []
    )
    can_return_current_phase = bool(
        current_phase
        and (
            request.user.is_staff
            or current_phase.reviewers.filter(pk=request.user.pk).exists()
            or ticket.reviewers.filter(pk=request.user.pk).exists()
        )
    )
    phase_artifact_forms = []
    phase_assignee_forms = []
    for phase in phase_tickets:
        phase_assignee_forms.append(
            {
                "phase": phase,
                "form": (
                    submitted_phase_assignee_form
                    if submitted_phase_assignee_form
                    and submitted_phase_ticket_id == phase.id
                    else TicketAssigneesForm(instance=phase)
                ),
            }
        )
        output_types = set(
            phase.template_phase.output_definitions.values_list(
                "output_type", flat=True
            )
            if phase.template_phase
            else []
        )
        output_choices = [
            choice
            for choice in StageArtifactForm().fields["output_type"].choices
            if choice[0] in output_types
        ]
        phase_artifact_forms.append(
            {
                "phase": phase,
                "form": (
                    submitted_artifact_form
                    if submitted_artifact_form
                    and submitted_artifact_form.prefix == f"artifact_{phase.id}"
                    else StageArtifactForm(
                        prefix=f"artifact_{phase.id}",
                        output_choices=output_choices or None,
                    )
                ),
            }
        )
    required_outputs_by_phase = {
        phase.id: list(
            phase.template_phase.output_definitions.filter(is_required=True)
            if phase.template_phase
            else []
        )
        for phase in phase_tickets
    }
    stage_artifacts_by_phase = {
        phase.id: list(
            phase.stage_artifacts.select_related("updated_by").all()
        )
        for phase in phase_tickets
    }
    # 工程チケット直下の作業チケット
    sub_tasks = (
        ticket.children.filter(ticket_type="task")
        .prefetch_related("assignees", "reviewers")
        .order_by("id")
    )
    applications = (
        ApprovalApplication.objects.filter(stage__parent=ticket)
        .select_related("stage__template_phase", "submitted_by")
        .prefetch_related("approval_history__actor")
        .order_by("stage__template_phase__order", "chain_cycle", "application_no")
    )
    chain_groups = {}
    for application in applications:
        key = (application.stage_id, application.chain_cycle)
        if key not in chain_groups:
            chain_groups[key] = SimpleNamespace(
                cycle=application.chain_cycle,
                status_display=(
                    "クローズ"
                    if application.chain_status == "closed"
                    else "申請中"
                ),
                closed_at=application.chain_closed_at,
                stage=application.stage,
                applications=[],
            )
        chain_groups[key].applications.append(application)
    approval_chains = sorted(
        chain_groups.values(),
        key=lambda chain: (
            chain.stage.template_phase.order if chain.stage.template_phase else 0,
            chain.cycle,
        ),
        reverse=True,
    )
    audit_events = UpdateHistory.objects.filter(
        models.Q(project=ticket) | models.Q(ticket=ticket) | models.Q(stage__parent=ticket)
    ).select_related(
        "actor", "application"
    ).order_by("-created_at", "-id")[:100]

    return render(
        request,
        "tickets/detail.html",
        {
            "ticket": ticket,
            "outputs": outputs,
            "is_reviewer": is_reviewer,
            "phase_tickets": phase_tickets,
            "phase_assignee_forms": phase_assignee_forms,
            "current_phase": current_phase,
            "return_targets": return_targets,
            "can_return_current_phase": can_return_current_phase,
            "sub_tasks": sub_tasks,
            "approval_chains": approval_chains,
            "audit_events": audit_events,
            "assignees_form": assignees_form,
            "reviewers_form": reviewers_form,
            "required_outputs_by_phase": required_outputs_by_phase,
            "stage_artifacts_by_phase": stage_artifacts_by_phase,
            "phase_artifact_forms": phase_artifact_forms,
        },
    )


@login_required
@require_POST
@transaction.atomic
def phase_submit_approval_view(request, phase_ticket_id: int):
    phase_ticket = get_object_or_404(
        Ticket.objects.select_for_update(),
        pk=phase_ticket_id,
        ticket_type__in=("phase", "task"),
        status__in=("in_progress", "rejected"),
    )
    if not (
        request.user.is_staff
        or phase_ticket.assignees.filter(pk=request.user.pk).exists()
        or phase_ticket.root_ticket.assignees.filter(pk=request.user.pk).exists()
    ):
        return HttpResponseForbidden("この工程の担当者ではありません。")

    required_outputs = (
        phase_ticket.template_phase.output_definitions.filter(is_required=True)
        if phase_ticket.template_phase
        else []
    )
    missing_output_types = []
    for definition in required_outputs:
        artifact = phase_ticket.stage_artifacts.filter(
            output_type=definition.output_type
        ).first()
        if not artifact or not artifact.is_complete(definition.validation_rule):
            missing_output_types.append(definition.display_name)
    if missing_output_types:
        return HttpResponseForbidden(
            "必須Outputに必要な情報が不足しています: "
            + ", ".join(missing_output_types)
        )

    chain_cycle = _get_open_chain_cycle(phase_ticket)
    application_no = ApprovalApplication.objects.filter(
        stage=phase_ticket,
        chain_cycle=chain_cycle,
    ).count() + 1
    application = ApprovalApplication.objects.create(
        stage=phase_ticket,
        submitted_by=request.user,
        status="submitted",
        comment=(request.POST.get("comment") or "").strip(),
        application_no=application_no,
        chain_cycle=chain_cycle,
        target_commit_sha=root.base_commit_sha if (root := phase_ticket.root_ticket).base_commit_sha else "",
        snapshots=_snapshot_application(phase_ticket),
    )
    UpdateHistory.objects.create(
        ticket=phase_ticket,
        application=application,
        actor=request.user,
        project=phase_ticket.root_ticket,
        stage=phase_ticket,
        action="submitted",
        comment=application.comment,
        detail={"stage_id": phase_ticket.id, "cycle": chain_cycle},
    )
    phase_ticket.status = "pending_approval"
    phase_ticket.save(update_fields=["status"])
    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


@login_required
@require_POST
@transaction.atomic
def phase_approve_view(request, phase_ticket_id: int):
    phase_ticket = get_object_or_404(
        Ticket.objects.select_for_update(of=("self",)).select_related("parent", "template_phase"),
        pk=phase_ticket_id,
        ticket_type__in=("phase", "task"),
        status="pending_approval",
    )
    is_phase_reviewer = phase_ticket.reviewers.filter(pk=request.user.pk).exists()
    is_root_reviewer = phase_ticket.root_ticket.reviewers.filter(pk=request.user.pk).exists()
    if not (is_phase_reviewer or is_root_reviewer):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    application = (
        ApprovalApplication.objects.filter(
            stage=phase_ticket,
            chain_status="open",
            status="submitted",
        )
        .order_by("-chain_cycle", "-application_no")
        .first()
    )
    if application:
        review_comment = (request.POST.get("comment") or "").strip()
        closed_at = timezone.now()
        application.status = "approved"
        application.chain_status = "closed"
        application.chain_closed_at = closed_at
        application.chain_closed_reason = "completed"
        application.save(
            update_fields=[
                "status",
                "chain_status",
                "chain_closed_at",
                "chain_closed_reason",
            ]
        )
        ApprovalApplication.objects.filter(
            stage=phase_ticket,
            chain_cycle=application.chain_cycle,
        ).update(
            chain_status="closed",
            chain_closed_at=closed_at,
            chain_closed_reason="completed",
        )
        ApprovalHistory.objects.create(
            application=application,
            decision="approved",
            actor=request.user,
            comment=review_comment,
        )
        UpdateHistory.objects.create(
            ticket=phase_ticket,
            application=application,
            actor=request.user,
            action="approved",
            comment=review_comment,
            detail={"cycle": application.chain_cycle},
        )
        UpdateHistory.objects.create(
            ticket=phase_ticket,
            application=application,
            actor=request.user,
            action="chain_closed",
            detail={
                "cycle": application.chain_cycle,
                "result": "approved",
            },
        )

    phase_ticket.status = "completed"
    phase_ticket.save(update_fields=["status"])
    UpdateHistory.objects.create(
        ticket=phase_ticket,
        actor=request.user,
        action="phase_completed",
        detail={"application_id": application.id if application else None},
    )

    # 工程チケットの場合、次の順序の工程を「対応中」に進める（全完了なら親も完了）
    if phase_ticket.ticket_type == "phase" and phase_ticket.parent:
        siblings = list(
            Ticket.objects.select_for_update(of=("self",))
            .filter(parent=phase_ticket.parent, ticket_type="phase")
            .select_related("template_phase")
            .order_by("template_phase__order", "id")
        )
        next_started = False
        for sib in siblings:
            if sib.status == "not_started":
                sib.status = "in_progress"
                sib.save(update_fields=["status"])
                UpdateHistory.objects.create(
                    ticket=sib,
                    actor=request.user,
                    action="phase_started",
                    detail={"previous_phase_id": phase_ticket.id},
                )
                next_started = True
                break

        if not next_started and all(s.status == "completed" for s in siblings):
            parent = phase_ticket.parent
            parent.status = "completed"
            parent.save(update_fields=["status"])

    phase_type = (
        phase_ticket.template_phase.phase_type
        if phase_ticket.template_phase
        else None
    )
    root = phase_ticket.root_ticket
    if phase_type == "coding":
        fork_output = root.outputs.filter(stage="fork_main").order_by("-id").first()
        if fork_output:
            fork_output.status = "building"
            fork_output.approved_by = request.user
            fork_output.approved_at = timezone.now()
            fork_output.save(
                update_fields=["status", "approved_by", "approved_at"]
            )
            enqueue_merge_and_build_fork_main(fork_output)
    elif phase_type == "acceptance_test":
        enqueue_create_upstream_mr(root)

    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


@login_required
@require_POST
@transaction.atomic
def phase_reject_view(request, phase_ticket_id: int):
    phase_ticket = get_object_or_404(
        Ticket.objects.select_for_update(of=("self",)).select_related(
            "parent", "template_phase"
        ),
        pk=phase_ticket_id,
        ticket_type="phase",
        status="pending_approval",
    )
    is_phase_reviewer = phase_ticket.reviewers.filter(pk=request.user.pk).exists()
    is_root_reviewer = phase_ticket.root_ticket.reviewers.filter(pk=request.user.pk).exists()
    if not (request.user.is_staff or is_phase_reviewer or is_root_reviewer):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    application = (
        ApprovalApplication.objects.filter(
            stage=phase_ticket,
            chain_status="open",
            status="submitted",
        )
        .order_by("-chain_cycle", "-application_no")
        .first()
    )
    review_comment = (request.POST.get("comment") or "").strip()
    if application:
        application.status = "rejected"
        application.save(update_fields=["status"])
        ApprovalHistory.objects.create(
            application=application,
            decision="rejected",
            actor=request.user,
            comment=review_comment,
        )
        UpdateHistory.objects.create(
            ticket=phase_ticket,
            application=application,
            actor=request.user,
            action="rejected",
            comment=review_comment,
            detail={"cycle": application.chain_cycle},
        )

    phase_ticket.status = "rejected"
    phase_ticket.save(update_fields=["status"])

    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


def _return_to_template_phase(
    *,
    phase_ticket: Ticket,
    actor,
    comment: str,
    target_phase: ProcessTemplatePhase,
    rejected_application: ApprovalApplication | None = None,
) -> None:
    current_phase = phase_ticket.template_phase
    if (
        not phase_ticket.parent
        or not current_phase
        or target_phase.template_id != current_phase.template_id
        or target_phase.order >= current_phase.order
    ):
        raise ValueError("差し戻し先工程は現在の工程より前に設定してください。")

    siblings = list(
        Ticket.objects.select_for_update(of=("self",))
        .filter(parent=phase_ticket.parent, ticket_type="phase")
        .select_related("template_phase")
        .order_by("template_phase__order", "id")
    )
    target_ticket = next(
        (
            sibling
            for sibling in siblings
            if sibling.template_phase_id == target_phase.id
        ),
        None,
    )
    if target_ticket is None:
        raise ValueError("差し戻し先の工程チケットが見つかりません。")

    for sibling in siblings:
        if not sibling.template_phase:
            continue
        order = sibling.template_phase.order
        if not target_phase.order <= order <= current_phase.order:
            continue

        open_application = (
            ApprovalApplication.objects.filter(
                stage=sibling,
                chain_status="open",
            )
            .order_by("-chain_cycle", "-application_no")
            .first()
        )
        if open_application:
            open_applications = ApprovalApplication.objects.filter(
                stage=sibling,
                chain_cycle=open_application.chain_cycle,
                chain_status="open",
            )
            for application in open_applications.filter(status="submitted"):
                application.status = "rejected"
                application.save(update_fields=["status"])
                ApprovalHistory.objects.create(
                    application=application,
                    decision="rejected",
                    actor=actor,
                    comment=comment,
                )
                UpdateHistory.objects.create(
                    ticket=sibling,
                    application=application,
                    actor=actor,
                    action="rejected",
                    comment=comment,
                    detail={"reason": "stage_rollback"},
                )
            open_applications.update(
                chain_status="closed",
                chain_closed_at=timezone.now(),
                chain_closed_reason="stage_rollback",
            )

        sibling.status = (
            "in_progress" if sibling.pk == target_ticket.pk else "not_started"
        )
        sibling.save(update_fields=["status"])

    phase_ticket.parent.status = "in_progress"
    phase_ticket.parent.save(update_fields=["status"])
    UpdateHistory.objects.create(
        ticket=phase_ticket,
        application=rejected_application,
        actor=actor,
        project=phase_ticket.parent,
        stage=phase_ticket,
        action="returned",
        comment=comment,
        detail={
            "reject_to_phase_id": target_phase.id,
            "target_ticket_id": target_ticket.id,
        },
    )
    UpdateHistory.objects.create(
        ticket=target_ticket,
        actor=actor,
        project=phase_ticket.parent,
        stage=target_ticket,
        action="phase_started",
        comment=comment,
        detail={"returned_from_phase_id": phase_ticket.id},
    )


@login_required
@require_POST
@transaction.atomic
def phase_return_view(request, ticket_id: int):
    project = get_object_or_404(
        Ticket.objects.select_for_update(of=("self",)),
        pk=ticket_id,
        ticket_type="project",
    )
    phase_tickets = list(
        Ticket.objects.select_for_update(of=("self",))
        .filter(parent=project, ticket_type="phase")
        .select_related("template_phase")
        .order_by("template_phase__order", "id")
    )
    active_phases = [
        phase
        for phase in phase_tickets
        if phase.status in ("in_progress", "pending_approval", "rejected")
    ]
    if len(active_phases) != 1:
        return HttpResponseBadRequest("現在の工程を特定できません。")
    phase_ticket = active_phases[0]
    is_phase_reviewer = phase_ticket.reviewers.filter(pk=request.user.pk).exists()
    is_root_reviewer = project.reviewers.filter(pk=request.user.pk).exists()
    if not (request.user.is_staff or is_phase_reviewer or is_root_reviewer):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    if not phase_ticket.template_phase:
        return HttpResponseBadRequest("現在工程のテンプレート設定がありません。")
    target_phase_id = request.POST.get("target_phase_id")
    target_phase = phase_ticket.template_phase.reject_to_phases.filter(
        pk=target_phase_id
    ).first()
    if not target_phase:
        return HttpResponseBadRequest("テンプレートで許可された戻り先候補を選択してください。")

    comment = (request.POST.get("comment") or "").strip()
    _return_to_template_phase(
        phase_ticket=phase_ticket,
        actor=request.user,
        comment=comment,
        target_phase=target_phase,
    )
    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


@csrf_exempt
@require_POST
@transaction.atomic
def gitlab_webhook_view(request):
    expected = os.environ.get("GITLAB_WEBHOOK_SECRET", "")
    received = request.headers.get("X-Gitlab-Token", "")
    if not expected or not hmac.compare_digest(expected, received):
        return HttpResponseForbidden("Invalid webhook token")

    payload = json.loads(request.body.decode("utf-8"))
    object_kind = payload.get("object_kind")
    project = payload.get("project") or {}
    path_with_ns = project.get("path_with_namespace", "")
    project_slug = path_with_ns.rsplit("/", 1)[-1] if path_with_ns else project.get("name", "")
    attrs = payload.get("object_attributes") or {}

    if object_kind == "pipeline":
        match = TICKET_PATH_RE.match(project_slug)
        if not match:
            return JsonResponse({"ignored": True, "reason": "not ticket project"})

        if attrs.get("ref") != "main":
            return JsonResponse({"ignored": True, "reason": "not main pipeline"})

        ticket = Ticket.objects.select_for_update().get(pk=int(match.group(1)))
        output = (
            TicketOutput.objects.select_for_update()
            .filter(ticket=ticket, stage="fork_main")
            .order_by("-id")
            .first()
        )
        if not output:
            return JsonResponse({"ignored": True, "reason": "no fork_main output"})

        pipeline_status = attrs.get("status")
        pipeline_id = attrs.get("id")
        web_url = project.get("web_url", "").rstrip("/")
        output.pipeline_id = pipeline_id
        if web_url and pipeline_id:
            output.pipeline_url = f"{web_url}/-/pipelines/{pipeline_id}"
            output.artifact_url = f"{web_url}/-/pipelines/{pipeline_id}/builds"

        if pipeline_status == "success":
            output.status = "build_passed"
            output.head_commit_sha = attrs.get("sha", "")
            output.save(
                update_fields=[
                    "pipeline_id",
                    "pipeline_url",
                    "artifact_url",
                    "head_commit_sha",
                    "status",
                ]
            )
            ticket.status = "completed"
            ticket.save(update_fields=["status"])
        elif pipeline_status == "failed":
            output.status = "build_failed"
            output.save(
                update_fields=["pipeline_id", "pipeline_url", "artifact_url", "status"]
            )

        return JsonResponse({"ok": True})

    if object_kind != "merge_request":
        return JsonResponse({"ignored": True, "reason": "unsupported object_kind"})

    action = attrs.get("action")
    source_branch = attrs.get("source_branch", "")
    target_branch = attrs.get("target_branch", "")

    if (
        source_branch == "develop"
        and target_branch == "main"
        and attrs.get("source_project_id") == attrs.get("target_project_id")
        and action in ("open", "reopen")
    ):
        match = TICKET_PATH_RE.match(project_slug)
        if not match:
            return JsonResponse({"ignored": True})
        ticket = Ticket.objects.select_for_update().get(pk=int(match.group(1)))
        TicketOutput.objects.update_or_create(
            ticket=ticket,
            stage="fork_main",
            mr_iid=attrs["iid"],
            defaults={
                "target_project_id": attrs["target_project_id"],
                "mr_url": attrs.get("url", ""),
                "status": "pending_approval",
            },
        )
        return JsonResponse({"ok": True})

    if (
        source_branch == "main"
        and target_branch == "develop"
        and attrs.get("source_project_id") != attrs.get("target_project_id")
        and action in ("open", "reopen", "merge")
    ):
        source = attrs.get("source") or {}
        src_path = source.get("path_with_namespace", "")
        src_slug = src_path.rsplit("/", 1)[-1] if src_path else source.get("name", "")
        match = TICKET_PATH_RE.match(src_slug)
        if not match:
            return JsonResponse({"ignored": True})
        ticket = Ticket.objects.select_for_update().get(pk=int(match.group(1)))
        TicketOutput.objects.update_or_create(
            ticket=ticket,
            stage="upstream_develop",
            mr_iid=attrs["iid"],
            defaults={
                "target_project_id": attrs["target_project_id"],
                "mr_url": attrs.get("url", ""),
                "status": "merged" if action == "merge" else "pending_approval",
            },
        )
        return JsonResponse({"ok": True})

    return JsonResponse({"ignored": True, "reason": "not target MR event"})


@login_required
@require_POST
@transaction.atomic
def approve_fork_main_view(request, output_id: int):
    output = get_object_or_404(
        TicketOutput.objects.select_for_update().select_related("ticket"),
        pk=output_id,
        stage="fork_main",
    )
    if not output.ticket.reviewers.filter(pk=request.user.pk).exists():
        return HttpResponseForbidden("このチケットの確認者ではありません。")

    output.approved_by = request.user
    output.approved_at = timezone.now()
    output.status = "building"
    output.save(update_fields=["approved_by", "approved_at", "status"])
    enqueue_merge_and_build_fork_main(output)
    return redirect("tickets:detail", ticket_id=output.ticket_id)


@csrf_exempt
@require_POST
@transaction.atomic
def internal_fork_completed_view(request, ticket_id: int):
    expected = os.environ.get("GITLAB_WEBHOOK_SECRET", "")
    received = request.headers.get("X-Internal-Token", "")
    if not expected or not hmac.compare_digest(expected, received):
        return HttpResponseForbidden("Invalid internal token")

    payload = json.loads(request.body.decode("utf-8"))
    ticket = get_object_or_404(Ticket.objects.select_for_update(), pk=ticket_id)
    ticket.forked_project_id = payload.get("forked_project_id")
    ticket.forked_url = payload.get("forked_url", "")
    ticket.base_commit_sha = payload.get("base_commit_sha", "")
    ticket.save(update_fields=["forked_project_id", "forked_url", "base_commit_sha"])
    return JsonResponse({"ok": True})


@login_required
@staff_required
def ticket_manage_view(request):
    repos = UpstreamRepository.objects.filter(is_active=True).order_by("name")
    templates = (
        ProcessTemplate.objects.filter(is_active=True)
        .prefetch_related("phases__reject_to_phases")
        .order_by("name")
    )
    return render(
        request,
        "tickets/manage.html",
        {"repos": repos, "templates": templates},
    )


@login_required
@staff_required
@transaction.atomic
def upstream_repo_create_view(request):
    if request.method == "POST":
        form = UpstreamRepositoryForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect("tickets:manage")
    else:
        form = UpstreamRepositoryForm()
    return render(
        request,
        "tickets/upstream_repo_form.html",
        {"form": form, "is_edit": False},
    )


@login_required
@staff_required
@transaction.atomic
def upstream_repo_edit_view(request, repo_id: int):
    repo = get_object_or_404(UpstreamRepository, pk=repo_id)
    if request.method == "POST":
        form = UpstreamRepositoryForm(request.POST, instance=repo)
        if form.is_valid():
            form.save()
            return redirect("tickets:manage")
    else:
        form = UpstreamRepositoryForm(instance=repo)
    return render(
        request,
        "tickets/upstream_repo_form.html",
        {"form": form, "repo": repo, "is_edit": True},
    )


def _save_template_with_phases(form, formset) -> ProcessTemplate:
    template = form.save()
    formset.instance = template
    formset.save()

    # 保存済みの全工程を phase_type をキーにして辞書化
    saved_phases = {
        p.phase_type: p for p in ProcessTemplatePhase.objects.filter(template=template)
    }


    # 工程タイプで選択された差し戻し候補を、保存済み工程に紐づける
    for phase_form in formset.forms:
        if not phase_form.cleaned_data or phase_form.cleaned_data.get("DELETE"):
            continue
        ptype = phase_form.cleaned_data.get("phase_type")
        reject_types = phase_form.cleaned_data.get("reject_to_types", [])
        phase_obj = saved_phases.get(ptype)
        if phase_obj:
            phase_obj.reject_to_phases.set(
                saved_phases[reject_type]
                for reject_type in reject_types
                if reject_type in saved_phases
            )

    return template


@login_required
@staff_required
@transaction.atomic
def process_template_create_view(request):
    if request.method == "POST":
        form = ProcessTemplateForm(request.POST)
        formset = ProcessTemplatePhaseFormSet(request.POST)
        if form.is_valid() and formset.is_valid():
            template = _save_template_with_phases(form, formset)
            return redirect("tickets:process_template_edit", template_id=template.id)
    else:
        form = ProcessTemplateForm()
        # 初期表示としてV字の7工程を順番通りプリセット表示
        initial_phases = [
            {"order": i + 1, "phase_type": code}
            for i, (code, _) in enumerate(ProcessTemplatePhase.PHASE_TYPE_CHOICES)
        ]
        formset = ProcessTemplatePhaseFormSet(initial=initial_phases)

    return render(
        request,
        "tickets/process_template_form.html",
        {"form": form, "formset": formset, "is_edit": False},
    )


@login_required
@staff_required
@transaction.atomic
def process_template_edit_view(request, template_id: int):
    template = get_object_or_404(ProcessTemplate, pk=template_id)
    if request.method == "POST":
        form = ProcessTemplateForm(request.POST, instance=template)
        formset = ProcessTemplatePhaseFormSet(request.POST, instance=template)
        if form.is_valid() and formset.is_valid():
            _save_template_with_phases(form, formset)
            saved_output_formsets = []
            for phase in template.phases.all():
                prefix = f"outputs_{phase.pk}"
                output_formset = ProcessTemplatePhaseOutputFormSet(
                    request.POST,
                    instance=phase,
                    prefix=prefix,
                )
                saved_output_formsets.append(output_formset)

            if all(output_formset.is_valid() for output_formset in saved_output_formsets):
                for output_formset in saved_output_formsets:
                    phase = output_formset.instance
                    desired_outputs = {}
                    for form in output_formset.forms:
                        cleaned_data = form.cleaned_data
                        if not cleaned_data or cleaned_data.get("DELETE"):
                            continue
                        output_type = cleaned_data.get("output_type")
                        if not output_type:
                            continue
                        desired_outputs[output_type] = {
                            "display_name": cleaned_data["display_name"],
                            "is_required": cleaned_data["is_required"],
                            "validation_rule": cleaned_data["validation_rule"] or {},
                        }

                    phase.output_definitions.all().delete()
                    for output_type, values in desired_outputs.items():
                        ProcessTemplatePhaseOutput.objects.create(
                            template_phase=phase,
                            output_type=output_type,
                            **values,
                        )
                return redirect("tickets:manage")
            phase_output_formsets = saved_output_formsets
        else:
            phase_output_formsets = [
                ProcessTemplatePhaseOutputFormSet(
                    request.POST,
                    instance=phase,
                    prefix=f"outputs_{phase.pk}",
                )
                for phase in template.phases.all()
            ]
    else:
        form = ProcessTemplateForm(instance=template)
        formset = ProcessTemplatePhaseFormSet(instance=template)
        phase_output_formsets = [
            ProcessTemplatePhaseOutputFormSet(
                instance=phase,
                prefix=f"outputs_{phase.pk}",
            )
            for phase in template.phases.all()
        ]

    return render(
        request,
        "tickets/process_template_form.html",
        {
            "form": form,
            "formset": formset,
            "phase_output_formsets": phase_output_formsets,
            "template": template,
            "is_edit": True,
        },
    )
