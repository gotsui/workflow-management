import hmac
import json
import os
import re
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .forms import (
    ProcessTemplateForm,
    ProcessTemplatePhaseFormSet,
    TicketAssigneesForm,
    TicketCreateForm,
    TicketReviewersForm,
    UpstreamRepositoryForm,
)
from .models import (
    ProcessTemplate,
    ProcessTemplatePhase,
    Ticket,
    TicketOutput,
    UpstreamRepository,
)
from .tasks import (
    enqueue_dev_clones,
    enqueue_gitlab_fork,
    enqueue_merge_and_build_fork_main,
)


TICKET_PATH_RE = re.compile(r"^ticket-(\d+)$")

# 管理者チェック用デコレータ
staff_required = user_passes_test(lambda u: u.is_staff)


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
    outputs = ticket.outputs.order_by("id")
    is_reviewer = ticket.reviewers.filter(pk=request.user.pk).exists()

    # 子工程チケット（order順）
    phase_tickets = (
        ticket.children.filter(ticket_type="phase")
        .select_related("template_phase__reject_to_phase")
        .prefetch_related("assignees", "reviewers", "children")
        .order_by("template_phase__order", "id")
    )
    # 工程チケット直下の作業チケット
    sub_tasks = (
        ticket.children.filter(ticket_type="task")
        .prefetch_related("assignees", "reviewers")
        .order_by("id")
    )

    return render(
        request,
        "tickets/detail.html",
        {
            "ticket": ticket,
            "outputs": outputs,
            "is_reviewer": is_reviewer,
            "phase_tickets": phase_tickets,
            "sub_tasks": sub_tasks,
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

    phase_ticket.status = "completed"
    phase_ticket.save(update_fields=["status"])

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
                next_started = True
                break

        if not next_started and all(s.status == "completed" for s in siblings):
            parent = phase_ticket.parent
            parent.status = "completed"
            parent.save(update_fields=["status"])

    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


@login_required
@require_POST
@transaction.atomic
def phase_reject_view(request, phase_ticket_id: int):
    phase_ticket = get_object_or_404(
        Ticket.objects.select_for_update(of=("self",)).select_related(
            "parent", "template_phase__reject_to_phase"
        ),
        pk=phase_ticket_id,
        ticket_type="phase",
        status="pending_approval",
    )
    is_phase_reviewer = phase_ticket.reviewers.filter(pk=request.user.pk).exists()
    is_root_reviewer = phase_ticket.root_ticket.reviewers.filter(pk=request.user.pk).exists()
    if not (is_phase_reviewer or is_root_reviewer):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    reject_target_tpl = (
        phase_ticket.template_phase.reject_to_phase
        if phase_ticket.template_phase
        else None
    )

    # テンプレートに差し戻し先が設定されている場合、その工程までまとめて巻き戻す
    if reject_target_tpl and phase_ticket.parent:
        target_order = reject_target_tpl.order
        current_order = phase_ticket.template_phase.order
        siblings = (
            Ticket.objects.select_for_update(of=("self",))
            .filter(parent=phase_ticket.parent, ticket_type="phase")
            .select_related("template_phase")
        )
        for sib in siblings:
            if not sib.template_phase:
                continue
            ord_val = sib.template_phase.order
            if ord_val == target_order:
                sib.status = "rejected"
                sib.save(update_fields=["status"])
            elif target_order < ord_val <= current_order:
                sib.status = "not_started"
                sib.save(update_fields=["status"])
    else:
        # 差し戻し先未設定の場合は自工程のみ差し戻し
        phase_ticket.status = "rejected"
        phase_ticket.save(update_fields=["status"])

    return redirect("tickets:detail", ticket_id=phase_ticket.root_ticket.id)


@login_required
@transaction.atomic
def ticket_assignees_edit_view(request, ticket_id: int):
    ticket = get_object_or_404(Ticket, pk=ticket_id)

    if request.method == "POST":
        before_usernames = set(
            ticket.assignees.values_list("username", flat=True)
        )
        form = TicketAssigneesForm(request.POST, instance=ticket)
        if form.is_valid():
            ticket = form.save()
            after_usernames = set(
                ticket.assignees.values_list("username", flat=True)
            )
            added_usernames = sorted(after_usernames - before_usernames)
            enqueue_dev_clones(ticket, added_usernames)
            return redirect("tickets:list")
    else:
        form = TicketAssigneesForm(instance=ticket)

    return render(
        request,
        "tickets/assignees_edit.html",
        {"ticket": ticket, "form": form},
    )


@login_required
@transaction.atomic
def ticket_reviewers_edit_view(request, ticket_id: int):
    ticket = get_object_or_404(Ticket, pk=ticket_id)

    if request.method == "POST":
        form = TicketReviewersForm(request.POST, instance=ticket)
        if form.is_valid():
            form.save()
            return redirect("tickets:detail", ticket_id=ticket.id)
    else:
        form = TicketReviewersForm(instance=ticket)

    return render(
        request,
        "tickets/reviewers_edit.html",
        {"ticket": ticket, "form": form},
    )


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
def upstream_repo_list_view(request):
    repos = UpstreamRepository.objects.all()
    return render(request, "tickets/upstream_repo_list.html", {"repos": repos})


@login_required
@staff_required
@transaction.atomic
def upstream_repo_create_view(request):
    if request.method == "POST":
        form = UpstreamRepositoryForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect("tickets:upstream_repo_list")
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
            return redirect("tickets:upstream_repo_list")
    else:
        form = UpstreamRepositoryForm(instance=repo)
    return render(
        request,
        "tickets/upstream_repo_form.html",
        {"form": form, "repo": repo, "is_edit": True},
    )


@login_required
@staff_required
def process_template_list_view(request):
    templates = ProcessTemplate.objects.prefetch_related("phases__reject_to_phase").all()
    return render(
        request,
        "tickets/process_template_list.html",
        {"templates": templates},
    )


def _save_template_with_phases(form, formset) -> ProcessTemplate:
    template = form.save()
    formset.instance = template
    formset.save()

    # 保存済みの全工程を phase_type をキーにして辞書化
    saved_phases = {
        p.phase_type: p for p in ProcessTemplatePhase.objects.filter(template=template)
    }

    # 選択された reject_to_type に基づいて自己参照（reject_to_phase）を紐づけ
    for phase_form in formset.forms:
        if not phase_form.cleaned_data or phase_form.cleaned_data.get("DELETE"):
            continue
        ptype = phase_form.cleaned_data.get("phase_type")
        reject_type = phase_form.cleaned_data.get("reject_to_type")
        phase_obj = saved_phases.get(ptype)
        if phase_obj:
            target_phase = saved_phases.get(reject_type) if reject_type else None
            if phase_obj.reject_to_phase != target_phase:
                phase_obj.reject_to_phase = target_phase
                phase_obj.save(update_fields=["reject_to_phase"])

    return template


@login_required
@staff_required
@transaction.atomic
def process_template_create_view(request):
    if request.method == "POST":
        form = ProcessTemplateForm(request.POST)
        formset = ProcessTemplatePhaseFormSet(request.POST)
        if form.is_valid() and formset.is_valid():
            _save_template_with_phases(form, formset)
            return redirect("tickets:process_template_list")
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
            return redirect("tickets:process_template_list")
    else:
        form = ProcessTemplateForm(instance=template)
        formset = ProcessTemplatePhaseFormSet(instance=template)

    return render(
        request,
        "tickets/process_template_form.html",
        {"form": form, "formset": formset, "template": template, "is_edit": True},
    )
