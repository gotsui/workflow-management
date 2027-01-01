import hmac
import json
import os
import re
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import models, transaction
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.http import HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import (
    ProcessTemplateForm,
    ProcessTemplatePhaseFormSet,
    ProcessTemplatePhaseInputFormSet,
    ProcessTemplatePhaseOutputForm,
    ProcessTemplatePhaseOutputFormSet,
    ProjectAssigneesForm,
    ProjectCreateForm,
    ProjectReviewersForm,
    StageArtifactForm,
    UpstreamRepositoryForm,
)
from .models import (
    ApprovalApplication,
    ApprovalChain,
    ApprovalHistory,
    ApplicationSnapshotItem,
    MergeRequestTracking,
    PhaseMember,
    ProcessTemplate,
    ProcessTemplatePhase,
    ProcessTemplatePhaseInput,
    ProcessTemplatePhaseOutput,
    Project,
    ProjectMember,
    ProjectPhase,
    StageArtifact,
    UpstreamRepository,
    UpdateHistory,
)
from .tasks import (
    enqueue_create_upstream_mr,
    enqueue_dev_clones,
    enqueue_gitlab_fork,
    enqueue_merge_and_build_fork_main,
)


PROJECT_PATH_RE = re.compile(r"^ticket-(\d+)$")
staff_required = user_passes_test(lambda u: u.is_staff)


def _get_project_for_gitlab_webhook(project_data: dict, fallback_slug: str = "") -> Project | None:
    projects = Project.objects.select_for_update()
    gitlab_project_id = project_data.get("id")
    if gitlab_project_id:
        project = projects.filter(forked_project_id=gitlab_project_id).first()
        if project:
            return project

    web_url = (project_data.get("web_url") or "").rstrip("/")
    if web_url:
        project = projects.filter(forked_url=web_url).first()
        if project:
            return project

    match = PROJECT_PATH_RE.match(fallback_slug)
    if match:
        return projects.filter(pk=int(match.group(1))).first()
    return None


def _get_open_chain_cycle(phase: ProjectPhase) -> int:
    chain = (
        ApprovalApplication.objects.filter(stage=phase, chain_status="open")
        .order_by("-chain_cycle")
        .first()
    )
    if chain:
        return chain.chain_cycle
    latest_cycle = (
        ApprovalApplication.objects.filter(stage=phase).aggregate(models.Max("chain_cycle"))["chain_cycle__max"]
        or 0
    )
    return latest_cycle + 1


def _inherit_previous_phase_inputs(*, previous_phase: ProjectPhase, next_phase: ProjectPhase) -> None:
    if not next_phase.template_phase:
        return
    definitions = next_phase.template_phase.input_definitions.filter(auto_inherit=True)
    for definition in definitions:
        source = previous_phase.stage_artifacts.filter(
            artifact_role="output",
            output_type=definition.input_type,
        ).first()
        if not source:
            continue
        source_fields = {
            field.name: getattr(source, field.name)
            for field in source._meta.fields
            if field.name not in (
                "id",
                "stage",
                "artifact_role",
                "status",
                "updated_by",
                "created_at",
                "updated_at",
            )
        }
        StageArtifact.objects.update_or_create(
            stage=next_phase,
            artifact_role="input",
            output_type=definition.input_type,
            defaults={
                **source_fields,
                "stage": next_phase,
                "artifact_role": "input",
                "status": "ready",
                "updated_by": source.updated_by,
            },
        )


def _snapshot_application(phase: ProjectPhase) -> list[dict]:
    project = phase.project
    snapshots = []
    seen = set()

    def add_snapshot(snapshot: dict) -> None:
        key = (
            snapshot.get("output_type"),
            snapshot.get("reference"),
            snapshot.get("commit_sha"),
            snapshot.get("artifact_uri"),
            snapshot.get("mr_iid"),
        )
        if key not in seen:
            seen.add(key)
            snapshots.append(snapshot)

    for artifact in phase.stage_artifacts.filter(artifact_role="output"):
        add_snapshot({
            "artifact_role": artifact.artifact_role,
            "kind": (
                "document" if artifact.output_type.startswith("document")
                or artifact.output_type.startswith("test_report")
                else "evidence" if artifact.output_type.startswith("evidence")
                else "build" if artifact.output_type.startswith("build")
                else "mr" if artifact.output_type.startswith("mr") or "mr_" in artifact.output_type
                else "code"
            ),
            "output_type": artifact.output_type,
            "reference": artifact.mr_url or artifact.artifact_uri or artifact.alfresco_node_id,
            "version_id": artifact.version_id,
            "content_hash": artifact.content_hash or artifact.artifact_hash,
            "commit_sha": artifact.commit_sha,
            "artifact_id": str(artifact.pipeline_id) if artifact.pipeline_id else artifact.alfresco_node_id,
            "artifact_uri": artifact.artifact_uri,
            "artifact_hash": artifact.artifact_hash,
            "pipeline_id": artifact.pipeline_id,
            "mr_iid": artifact.mr_iid,
            "mr_url": artifact.mr_url,
            "parsed_metadata": artifact.metadata,
        })

    for mr in project.project_merge_requests.all():
        kind = "build" if mr.pipeline_id or mr.artifact_uri else "code"
        add_snapshot({
            "kind": kind,
            "output_type": (
                "build_artifact" if kind == "build"
                else "upstream_mr" if mr.purpose == "upstream_develop"
                else "mr_develop_to_main"
            ),
            "reference": mr.mr_url,
            "commit_sha": mr.head_commit_sha,
            "pipeline_id": mr.pipeline_id,
            "artifact_id": str(mr.pipeline_id) if mr.pipeline_id else "",
            "artifact_uri": mr.artifact_uri,
            "content_hash": mr.artifact_uri,
            "mr_iid": mr.mr_iid,
            "mr_url": mr.mr_url,
            "parsed_metadata": {
                "purpose": mr.purpose,
                "mr_iid": mr.mr_iid,
                "output_status": mr.status,
            },
        })
    return snapshots


@login_required
def project_list_view(request):
    projects = (
        Project.objects.select_related("reporter", "upstream_repository", "template")
        .prefetch_related("project_merge_requests")
        .all()
    )
    return render(request, "tickets/list.html", {"projects": projects})


@login_required
def project_search_view(request):
    query = request.GET.get("q", "").strip()
    projects = []
    matched_snapshots_by_project = {}

    if query:
        phase_type_values = [
            value
            for value, label in ProcessTemplatePhase.PHASE_TYPE_CHOICES
            if query.casefold() in label.casefold()
        ]
        project_ids = set(
            Project.objects.filter(
                Q(code__icontains=query)
                | Q(title__icontains=query)
                | Q(description__icontains=query)
                | Q(status__icontains=query)
                | Q(target_namespace__icontains=query)
                | Q(forked_url__icontains=query)
                | Q(base_commit_sha__icontains=query)
                | Q(reporter__username__icontains=query)
                | Q(upstream_repository__name__icontains=query)
                | Q(upstream_repository__gitlab_url__icontains=query)
                | Q(template__name__icontains=query)
                | Q(members__user__username__icontains=query)
                | Q(phases__members__user__username__icontains=query)
            ).values_list("id", flat=True)
        )

        artifact_query = (
            Q(alfresco_node_id__icontains=query)
            | Q(version_id__icontains=query)
            | Q(content_hash__icontains=query)
            | Q(commit_sha__icontains=query)
            | Q(pipeline_url__icontains=query)
            | Q(artifact_uri__icontains=query)
            | Q(artifact_hash__icontains=query)
            | Q(mr_url__icontains=query)
            | Q(metadata_text__icontains=query)
            | Q(pipeline_id_text__icontains=query)
            | Q(mr_iid_text__icontains=query)
            | Q(target_project_id_text__icontains=query)
            | Q(output_type__icontains=query)
        )
        output_type_values = [
            value
            for value, label in StageArtifact.OUTPUT_TYPE_CHOICES
            if query.casefold() in label.casefold()
        ]
        if output_type_values:
            artifact_query |= Q(output_type__in=output_type_values)
        project_ids.update(
            StageArtifact.objects.annotate(
                metadata_text=Cast("metadata", TextField()),
                pipeline_id_text=Cast("pipeline_id", TextField()),
                mr_iid_text=Cast("mr_iid", TextField()),
                target_project_id_text=Cast("target_project_id", TextField()),
            ).filter(artifact_query).values_list("stage__project_id", flat=True)
        )

        project_ids.update(
            ProjectPhase.objects.filter(
                Q(phase_type__icontains=query)
                | Q(phase_type__in=phase_type_values)
                | Q(status__icontains=query)
                | Q(template_phase__in=ProcessTemplatePhaseOutput.objects.filter(
                    display_name__icontains=query
                ).values("template_phase_id"))
                | Q(template_phase__in=ProcessTemplatePhaseInput.objects.filter(
                    display_name__icontains=query
                ).values("template_phase_id"))
            ).values_list("project_id", flat=True)
        )

        merge_request_query = (
            Q(purpose__icontains=query)
            | Q(mr_url__icontains=query)
            | Q(head_commit_sha__icontains=query)
            | Q(status__icontains=query)
            | Q(pipeline_url__icontains=query)
            | Q(artifact_uri__icontains=query)
            | Q(pipeline_id_text__icontains=query)
            | Q(mr_iid_text__icontains=query)
            | Q(source_project_id_text__icontains=query)
            | Q(target_project_id_text__icontains=query)
        )
        project_ids.update(
            MergeRequestTracking.objects.annotate(
                pipeline_id_text=Cast("pipeline_id", TextField()),
                mr_iid_text=Cast("mr_iid", TextField()),
                source_project_id_text=Cast("source_project_id", TextField()),
                target_project_id_text=Cast("target_project_id", TextField()),
            ).filter(merge_request_query).values_list("project_id", flat=True)
        )

        project_ids.update(
            ApprovalApplication.objects.filter(
                Q(status__icontains=query)
                | Q(comment__icontains=query)
                | Q(target_commit_sha__icontains=query)
                | Q(chain_closed_reason__icontains=query)
                | Q(submitted_by__username__icontains=query)
            ).values_list("stage__project_id", flat=True)
        )
        project_ids.update(
            ApprovalHistory.objects.filter(
                Q(decision__icontains=query)
                | Q(comment__icontains=query)
                | Q(actor__username__icontains=query)
            ).values_list("application__stage__project_id", flat=True)
        )
        update_history_query = (
            Q(action__icontains=query)
            | Q(comment__icontains=query)
            | Q(entity_type__icontains=query)
            | Q(entity_id__icontains=query)
            | Q(request_id__icontains=query)
            | Q(detail_text__icontains=query)
            | Q(actor__username__icontains=query)
        )
        for project_id, phase_project_id in (
            UpdateHistory.objects.annotate(
                detail_text=Cast("detail", TextField())
            )
            .filter(update_history_query)
            .values_list("project_id", "stage__project_id")
        ):
            project_ids.update(
                related_project_id
                for related_project_id in (project_id, phase_project_id)
                if related_project_id
            )

        snapshot_query = (
            Q(output_type__icontains=query)
            | Q(kind__icontains=query)
            | Q(version_id__icontains=query)
            | Q(content_hash__icontains=query)
            | Q(commit_sha__icontains=query)
            | Q(artifact_uri__icontains=query)
            | Q(artifact_hash__icontains=query)
            | Q(mr_url__icontains=query)
            | Q(reference__icontains=query)
            | Q(parsed_metadata_text__icontains=query)
            | Q(pipeline_id_text__icontains=query)
            | Q(mr_iid_text__icontains=query)
        )
        snapshot_matches = (
            ApplicationSnapshotItem.objects.annotate(
                parsed_metadata_text=Cast("parsed_metadata", TextField()),
                pipeline_id_text=Cast("pipeline_id", TextField()),
                mr_iid_text=Cast("mr_iid", TextField()),
            )
            .filter(snapshot_query)
            .select_related("application__stage__project", "application__stage__template_phase")
        )
        for item in snapshot_matches:
            project_ids.add(item.application.stage.project_id)
            matched_snapshots_by_project.setdefault(
                item.application.stage.project_id, []
            ).append(item)

        projects = (
            Project.objects.filter(id__in=project_ids)
            .select_related("reporter", "upstream_repository", "template")
            .prefetch_related(
                "phases__template_phase",
                "phases__stage_artifacts",
                "project_merge_requests",
            )
            .order_by("-id")
        )
        output_type_labels = dict(StageArtifact.OUTPUT_TYPE_CHOICES)
        projects = list(projects)
        for project in projects:
            for item in matched_snapshots_by_project.get(project.id, []):
                item.output_type_display = output_type_labels.get(
                    item.output_type, item.output_type
                )
                item.kind_display = item.kind
            project.matched_snapshots = matched_snapshots_by_project.get(project.id, [])

    return render(
        request,
        "tickets/search.html",
        {
            "query": query,
            "projects": projects,
        },
    )


@login_required
@staff_required
@transaction.atomic
def project_create_view(request):
    User = get_user_model()
    users = list(User.objects.filter(is_active=True).order_by("username"))
    templates = list(ProcessTemplate.objects.prefetch_related("phases").all())
    template_phases_map = {
        tpl.id: [
            {"id": p.id, "order": p.order, "name": p.get_phase_type_display()}
            for p in tpl.phases.all()
        ]
        for tpl in templates
    }

    if request.method == "POST":
        form = ProjectCreateForm(request.POST)
        if form.is_valid():
            project = form.save(commit=False)
            project.status = "in_progress"
            project.reporter = request.user
            project.save()

            for user in form.cleaned_data["assignees"]:
                ProjectMember.objects.get_or_create(project=project, user=user, role="assignee")
            for user in form.cleaned_data["reviewers"]:
                ProjectMember.objects.get_or_create(project=project, user=user, role="reviewer")

            all_phase_assignees = set(form.cleaned_data["assignees"])
            all_phase_reviewers = set(form.cleaned_data["reviewers"])
            if project.template:
                for tpl_phase in project.template.phases.all():
                    prefix = f"phase_{tpl_phase.id}_"
                    phase = ProjectPhase.objects.create(
                        project=project,
                        template_phase=tpl_phase,
                        phase_type=tpl_phase.phase_type,
                        sequence_no=tpl_phase.order,
                        status="in_progress" if tpl_phase.order == 1 else "not_started",
                        due_date=request.POST.get(f"{prefix}due_date") or None,
                    )
                    assignee_id = request.POST.get(f"{prefix}assignee")
                    reviewer_id = request.POST.get(f"{prefix}reviewer")
                    if assignee_id:
                        assignee = User.objects.filter(pk=assignee_id).first()
                        if assignee:
                            PhaseMember.objects.get_or_create(phase=phase, user=assignee, role="assignee")
                            ProjectMember.objects.get_or_create(project=project, user=assignee, role="assignee")
                            all_phase_assignees.add(assignee)
                    if reviewer_id:
                        reviewer = User.objects.filter(pk=reviewer_id).first()
                        if reviewer:
                            PhaseMember.objects.get_or_create(phase=phase, user=reviewer, role="reviewer")
                            ProjectMember.objects.get_or_create(project=project, user=reviewer, role="reviewer")
                            all_phase_reviewers.add(reviewer)

            enqueue_gitlab_fork(project)
            return redirect("tickets:detail", project_id=project.id)
    else:
        form = ProjectCreateForm()

    return render(request, "tickets/create.html", {
        "form": form,
        "templates": templates,
        "template_phases_map": template_phases_map,
        "users": users,
    })


@login_required
def project_detail_view(request, project_id: int):
    project = get_object_or_404(
        Project.objects.select_related("reporter", "upstream_repository", "template"),
        pk=project_id,
    )
    submitted_artifact_form = None

    if request.method == "POST" and request.POST.get("action") in (
        "register_stage_input",
        "register_stage_artifact",
    ):
        phase_id = request.POST.get("phase_id")
        phase = get_object_or_404(
            ProjectPhase,
            pk=phase_id,
            project=project,
            status__in=("in_progress", "rejected"),
        )
        if not (request.user.is_staff or phase.assignees.filter(pk=request.user.pk).exists() or project.assignees.filter(pk=request.user.pk).exists()):
            return HttpResponseForbidden("この工程のInput/Output登録権限がありません。")
        artifact_role = (
            "input"
            if request.POST.get("action") == "register_stage_input"
            else "output"
        )
        if artifact_role == "input":
            available_output_types = set(
                    phase.template_phase.input_definitions.filter(auto_inherit=False).values_list("input_type", flat=True)
                    if phase.template_phase else []
                )
        else:
            available_output_types = set(
                phase.template_phase.output_definitions.values_list("output_type", flat=True)
                if phase.template_phase else []
            )
        output_choices = [
            choice for choice in StageArtifactForm().fields["output_type"].choices
            if choice[0] in available_output_types
        ]
        output_type = request.POST.get(f"artifact_{phase.id}-output_type")
        if output_type not in available_output_types:
            return HttpResponseBadRequest("この工程では指定された成果物種別を登録できません。")
        submitted_artifact_form = StageArtifactForm(
            request.POST,
            prefix=f"artifact_{phase.id}",
            output_choices=output_choices or None,
            output_type=output_type,
        )
        if submitted_artifact_form.is_valid():
            values = submitted_artifact_form.cleaned_data
            if artifact_role == "input":
                definition = (
                    phase.template_phase.input_definitions.filter(input_type=values["output_type"]).first()
                    if phase.template_phase else None
                )
                validation_rule = None
            else:
                definition = (
                    phase.template_phase.output_definitions.filter(output_type=values["output_type"]).first()
                    if phase.template_phase else None
                )
                validation_rule = definition.validation_rule if definition else None
            candidate = StageArtifact(stage=phase, **values)
            artifact_status = (
                "ready" if artifact_role == "input" or candidate.is_complete(validation_rule)
                else "draft"
            )
            StageArtifact.objects.update_or_create(
                stage=phase,
                output_type=values["output_type"],
                artifact_role=artifact_role,
                defaults={
                    **values,
                    "stage": phase,
                    "artifact_role": artifact_role,
                    "updated_by": request.user,
                    "status": artifact_status,
                },
            )
            return redirect("tickets:detail", project_id=project.id)

    assignees_form = ProjectAssigneesForm(instance=project)
    reviewers_form = ProjectReviewersForm(instance=project)
    submitted_phase_assignee_form = None
    submitted_phase_id = None

    if request.method == "POST" and request.user.is_staff:
        action = request.POST.get("action")
        if action == "update_assignees":
            before_ids = set(project.assignees.values_list("id", flat=True))
            assignees_form = ProjectAssigneesForm(request.POST, instance=project)
            if assignees_form.is_valid():
                assignees_form.save()
                after_ids = set(project.assignees.values_list("id", flat=True))
                added = get_user_model().objects.filter(id__in=after_ids - before_ids)
                enqueue_dev_clones(project, sorted(added.values_list("username", flat=True)))
                return redirect("tickets:detail", project_id=project.id)
        elif action == "update_reviewers":
            reviewers_form = ProjectReviewersForm(request.POST, instance=project)
            if reviewers_form.is_valid():
                reviewers_form.save()
                return redirect("tickets:detail", project_id=project.id)
        elif action == "update_phase_assignees":
            phase = get_object_or_404(ProjectPhase, pk=request.POST.get("phase_id"), project=project)
            previous_ids = set(phase.assignees.values_list("id", flat=True))
            phase_assignees_form = ProjectAssigneesForm(request.POST, instance=phase)
            if phase_assignees_form.is_valid():
                with transaction.atomic():
                    phase_assignees_form.save()
                    added_assignees = phase.assignees.exclude(id__in=previous_ids)
                    for assignee in added_assignees:
                        ProjectMember.objects.get_or_create(project=project, user=assignee, role="assignee")
                    if added_assignees:
                        enqueue_dev_clones(project, sorted(added_assignees.values_list("username", flat=True)))
                return redirect("tickets:detail", project_id=project.id)
            submitted_phase_assignee_form = phase_assignees_form
            submitted_phase_id = phase.id
    elif request.method == "POST" and request.POST.get("action") == "update_phase_assignees":
        return HttpResponseForbidden("工程担当者の変更は管理者のみ実行できます。")

    outputs = project.project_merge_requests.order_by("id")
    is_reviewer = project.reviewers.filter(pk=request.user.pk).exists()
    phases = (
        project.phases.select_related("template_phase")
        .prefetch_related("template_phase__reject_to_phases", "members", "stage_artifacts")
        .order_by("sequence_no", "id")
    )
    active_phases = [p for p in phases if p.status in ("in_progress", "pending_approval", "rejected")]
    current_phase = active_phases[0] if len(active_phases) == 1 else None
    return_targets = (
        list(current_phase.template_phase.reject_to_phases.order_by("order"))
        if current_phase and current_phase.template_phase else []
    )
    can_return_current_phase = bool(
        current_phase and (
            request.user.is_staff
            or current_phase.reviewers.filter(pk=request.user.pk).exists()
            or project.reviewers.filter(pk=request.user.pk).exists()
        )
    )

    phase_assignee_forms = []
    phase_artifact_forms = []
    required_outputs_by_phase = {}
    stage_artifacts_by_phase = {}
    for phase in phases:
        phase_assignee_forms.append({
            "phase": phase,
            "form": (
                submitted_phase_assignee_form
                if submitted_phase_assignee_form and submitted_phase_id == phase.id
                else ProjectAssigneesForm(instance=phase)
            ),
        })
        output_definitions = list(
            phase.template_phase.output_definitions.all()
            if phase.template_phase else []
        )
        artifact_rows = []
        for definition in output_definitions:
            artifact = phase.stage_artifacts.filter(
                artifact_role="output",
                output_type=definition.output_type,
            ).first()
            row_prefix = f"artifact_{phase.id}"
            if (
                submitted_artifact_form
                and submitted_artifact_form.prefix == f"artifact_{phase.id}"
                and request.POST.get(f"artifact_{phase.id}-output_type") == definition.output_type
            ):
                row_form = submitted_artifact_form
            else:
                row_form = StageArtifactForm(
                    instance=artifact,
                    prefix=row_prefix,
                    output_type=definition.output_type,
                    show_output_type=False,
                )
            artifact_rows.append({
                "definition": definition,
                "artifact": artifact,
                "form": row_form,
                "prefix": row_prefix,
            })
        input_definitions = list(
            phase.template_phase.input_definitions.all()
            if phase.template_phase else []
        )
        input_rows = []
        for definition in input_definitions:
            artifact = phase.stage_artifacts.filter(
                artifact_role="input",
                output_type=definition.input_type,
            ).first()
            row_prefix = f"artifact_{phase.id}"
            if not definition.auto_inherit and (
                submitted_artifact_form
                and submitted_artifact_form.prefix == f"artifact_{phase.id}"
                and request.POST.get("action") == "register_stage_input"
                and request.POST.get(f"artifact_{phase.id}-output_type") == definition.input_type
            ):
                row_form = submitted_artifact_form
            elif not definition.auto_inherit:
                row_form = StageArtifactForm(
                    instance=artifact,
                    prefix=row_prefix,
                    output_type=definition.input_type,
                    show_output_type=False,
                )
            else:
                row_form = None
            input_rows.append({
                "definition": definition,
                "artifact": artifact,
                "form": row_form,
                "prefix": row_prefix,
            })
        phase_artifact_forms.append({
            "phase": phase,
            "form": submitted_artifact_form,
            "rows": artifact_rows,
            "input_rows": input_rows,
        })
        required_outputs_by_phase[phase.id] = list(
            phase.template_phase.output_definitions.filter(is_required=True)
            if phase.template_phase else []
        )
        stage_artifacts_by_phase[phase.id] = list(phase.stage_artifacts.select_related("updated_by").all())

    applications = (
        ApprovalApplication.objects.filter(stage__project=project)
        .select_related("stage__template_phase", "submitted_by")
        .prefetch_related("approval_history__actor")
        .order_by("stage__sequence_no", "chain_cycle", "application_no")
    )
    chain_groups = {}
    for application in applications:
        key = (application.stage_id, application.chain_cycle)
        if key not in chain_groups:
            chain_groups[key] = SimpleNamespace(
                cycle=application.chain_cycle,
                status_display="クローズ" if application.chain_status == "closed" else "申請中",
                closed_at=application.chain_closed_at,
                stage=application.stage,
                applications=[],
            )
        chain_groups[key].applications.append(application)
    approval_chains = sorted(
        chain_groups.values(),
        key=lambda chain: (chain.stage.sequence_no if chain.stage else 0, chain.cycle),
        reverse=True,
    )
    update_histories = (
        UpdateHistory.objects.filter(models.Q(project=project) | models.Q(stage__project=project))
        .select_related("actor", "application")
        .order_by("-created_at", "-id")[:100]
    )

    return render(request, "tickets/detail.html", {
        "project": project,
        "outputs": outputs,
        "is_reviewer": is_reviewer,
        "phases": phases,
        "phase_assignee_forms": phase_assignee_forms,
        "current_phase": current_phase,
        "return_targets": return_targets,
        "can_return_current_phase": can_return_current_phase,
        "approval_chains": approval_chains,
        "update_histories": update_histories,
        "assignees_form": assignees_form,
        "reviewers_form": reviewers_form,
        "required_outputs_by_phase": required_outputs_by_phase,
        "stage_artifacts_by_phase": stage_artifacts_by_phase,
        "phase_artifact_forms": phase_artifact_forms,
    })


@login_required
@require_POST
@transaction.atomic
def phase_submit_approval_view(request, phase_id: int):
    phase = get_object_or_404(
        ProjectPhase.objects.select_for_update(of=("self",)).select_related("project"),
        pk=phase_id,
        status__in=("in_progress", "rejected"),
    )
    project = phase.project
    if not (request.user.is_staff or phase.assignees.filter(pk=request.user.pk).exists() or project.assignees.filter(pk=request.user.pk).exists()):
        return HttpResponseForbidden("この工程の担当者ではありません。")

    required_outputs = (
        phase.template_phase.output_definitions.filter(is_required=True)
        if phase.template_phase else []
    )
    missing_output_types = []
    for definition in required_outputs:
        artifact = phase.stage_artifacts.filter(
            artifact_role="output",
            output_type=definition.output_type,
        ).first()
        if not artifact or not artifact.is_complete(definition.validation_rule):
            missing_output_types.append(definition.display_name)
    required_inputs = (
        phase.template_phase.input_definitions.filter(is_required=True)
        if phase.template_phase else []
    )
    for definition in required_inputs:
        artifact = phase.stage_artifacts.filter(
            artifact_role="input",
            output_type=definition.input_type,
        ).first()
        if not artifact:
            missing_output_types.append(f"{definition.display_name}（Input）")
    if missing_output_types:
        return HttpResponseForbidden("必須Outputに必要な情報が不足しています: " + ", ".join(missing_output_types))

    chain_cycle = _get_open_chain_cycle(phase)
    application_no = ApprovalApplication.objects.filter(stage=phase, chain_cycle=chain_cycle).count() + 1
    application = ApprovalApplication.objects.create(
        stage=phase,
        submitted_by=request.user,
        status="submitted",
        comment=(request.POST.get("comment") or "").strip(),
        application_no=application_no,
        chain_cycle=chain_cycle,
        target_commit_sha=project.base_commit_sha,
        snapshots=_snapshot_application(phase),
    )
    chain, _ = ApprovalChain.objects.get_or_create(
        phase=phase,
        cycle=chain_cycle,
        defaults={"status": "open", "closed_reason": ""},
    )
    application.chain = chain
    application.save(update_fields=["chain"])
    ApplicationSnapshotItem.objects.filter(application=application).delete()
    for snapshot in application.snapshots:
        ApplicationSnapshotItem.objects.create(
            application=application,
            output_type=snapshot.get("output_type", ""),
            kind=snapshot.get("kind") or "evidence",
            reference=snapshot.get("reference", ""),
            version_id=snapshot.get("version_id", ""),
            content_hash=snapshot.get("content_hash", ""),
            commit_sha=snapshot.get("commit_sha", ""),
            artifact_uri=snapshot.get("artifact_uri", ""),
            artifact_hash=snapshot.get("artifact_hash", ""),
            pipeline_id=snapshot.get("pipeline_id"),
            mr_iid=snapshot.get("mr_iid"),
            mr_url=snapshot.get("mr_url", ""),
            parsed_metadata=snapshot.get("parsed_metadata") or {},
        )
    UpdateHistory.objects.create(
        application=application,
        actor=request.user,
        project=project,
        stage=phase,
        action="submitted",
        comment=application.comment,
        detail={"stage_id": phase.id, "cycle": chain_cycle},
    )
    phase.status = "pending_approval"
    phase.save(update_fields=["status"])
    return redirect("tickets:detail", project_id=project.id)


@login_required
@require_POST
@transaction.atomic
def phase_approve_view(request, phase_id: int):
    phase = get_object_or_404(
        ProjectPhase.objects.select_for_update(of=("self",)).select_related("project"),
        pk=phase_id,
        status="pending_approval",
    )
    project = phase.project
    if not (phase.reviewers.filter(pk=request.user.pk).exists() or project.reviewers.filter(pk=request.user.pk).exists() or request.user.is_staff):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    application = (
        ApprovalApplication.objects.filter(stage=phase, chain_status="open", status="submitted")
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
        application.save(update_fields=["status", "chain_status", "chain_closed_at", "chain_closed_reason"])
        ApprovalApplication.objects.filter(stage=phase, chain_cycle=application.chain_cycle).update(
            chain_status="closed", chain_closed_at=closed_at, chain_closed_reason="completed"
        )
        if application.chain:
            application.chain.status = "closed"
            application.chain.closed_at = closed_at
            application.chain.closed_reason = "completed"
            application.chain.save(update_fields=["status", "closed_at", "closed_reason"])
        ApprovalHistory.objects.create(application=application, decision="approved", actor=request.user, comment=review_comment)
        UpdateHistory.objects.create(application=application, actor=request.user, project=project, stage=phase, action="approved", comment=review_comment, detail={"cycle": application.chain_cycle})
        UpdateHistory.objects.create(application=application, actor=request.user, project=project, stage=phase, action="chain_closed", detail={"cycle": application.chain_cycle, "result": "approved"})

    phase.status = "completed"
    phase.completed_at = timezone.now()
    phase.save(update_fields=["status", "completed_at"])
    UpdateHistory.objects.create(actor=request.user, project=project, stage=phase, action="phase_completed", detail={"application_id": application.id if application else None})

    siblings = list(
        ProjectPhase.objects.select_for_update(of=("self",))
        .filter(project=project)
        .order_by("sequence_no", "id")
    )
    next_started = False
    for sibling in siblings:
        if sibling.status == "not_started":
            sibling.status = "in_progress"
            sibling.started_at = timezone.now()
            sibling.save(update_fields=["status", "started_at"])
            _inherit_previous_phase_inputs(previous_phase=phase, next_phase=sibling)
            UpdateHistory.objects.create(actor=request.user, project=project, stage=sibling, action="phase_started", detail={"previous_phase_id": phase.id})
            next_started = True
            break
    if not next_started and all(sibling.status == "completed" for sibling in siblings):
        project.status = "completed"
        project.save(update_fields=["status"])

    phase_type = phase.template_phase.phase_type if phase.template_phase else None
    if phase_type == "coding":
        mr = project.project_merge_requests.filter(purpose="develop_to_main").order_by("-id").first()
        if mr:
            mr.status = "approved"
            mr.approved_by = request.user
            mr.approved_at = timezone.now()
            mr.save(update_fields=["status", "approved_by", "approved_at"])
            enqueue_merge_and_build_fork_main(mr)
    elif phase_type == "acceptance_test":
        enqueue_create_upstream_mr(project)

    return redirect("tickets:detail", project_id=project.id)


@login_required
@require_POST
@transaction.atomic
def phase_reject_view(request, phase_id: int):
    phase = get_object_or_404(
        ProjectPhase.objects.select_for_update(of=("self",)).select_related("project"),
        pk=phase_id,
        status="pending_approval",
    )
    project = phase.project
    if not (request.user.is_staff or phase.reviewers.filter(pk=request.user.pk).exists() or project.reviewers.filter(pk=request.user.pk).exists()):
        return HttpResponseForbidden("この工程の確認者ではありません。")

    application = (
        ApprovalApplication.objects.filter(stage=phase, chain_status="open", status="submitted")
        .order_by("-chain_cycle", "-application_no")
        .first()
    )
    review_comment = (request.POST.get("comment") or "").strip()
    if application:
        application.status = "rejected"
        application.save(update_fields=["status"])
        ApprovalHistory.objects.create(application=application, decision="rejected", actor=request.user, comment=review_comment)
        UpdateHistory.objects.create(application=application, actor=request.user, project=project, stage=phase, action="rejected", comment=review_comment, detail={"cycle": application.chain_cycle})

    phase.status = "rejected"
    phase.save(update_fields=["status"])
    return redirect("tickets:detail", project_id=project.id)


def _return_to_template_phase(*, phase: ProjectPhase, actor, comment: str, target_phase: ProcessTemplatePhase, rejected_application: ApprovalApplication | None = None) -> None:
    project = phase.project
    current_phase = phase.template_phase
    if not current_phase or target_phase.template_id != current_phase.template_id or target_phase.order >= current_phase.order:
        raise ValueError("差し戻し先工程は現在の工程より前に設定してください。")

    siblings = list(
        ProjectPhase.objects.select_for_update(of=("self",))
        .filter(project=project)
        .order_by("sequence_no", "id")
    )
    target = next((sibling for sibling in siblings if sibling.template_phase_id == target_phase.id), None)
    if target is None:
        raise ValueError("差し戻し先の工程が見つかりません。")

    for sibling in siblings:
        if not sibling.template_phase:
            continue
        order = sibling.template_phase.order
        if not target_phase.order <= order <= current_phase.order:
            continue
        open_application = (
            ApprovalApplication.objects.filter(stage=sibling, chain_status="open")
            .order_by("-chain_cycle", "-application_no")
            .first()
        )
        if open_application:
            open_applications = ApprovalApplication.objects.filter(stage=sibling, chain_cycle=open_application.chain_cycle, chain_status="open")
            for application in open_applications.filter(status="submitted"):
                application.status = "rejected"
                application.save(update_fields=["status"])
                ApprovalHistory.objects.create(application=application, decision="rejected", actor=actor, comment=comment)
                UpdateHistory.objects.create(application=application, actor=actor, project=project, stage=sibling, action="rejected", comment=comment, detail={"reason": "stage_rollback"})
            open_applications.update(chain_status="closed", chain_closed_at=timezone.now(), chain_closed_reason="stage_rollback")
        sibling.status = "in_progress" if sibling.pk == target.pk else "not_started"
        sibling.save(update_fields=["status"])

    project.status = "in_progress"
    project.save(update_fields=["status"])
    UpdateHistory.objects.create(application=rejected_application, actor=actor, project=project, stage=phase, action="returned", comment=comment, detail={"reject_to_phase_id": target_phase.id, "target_phase_id": target.id})
    UpdateHistory.objects.create(actor=actor, project=project, stage=target, action="phase_started", comment=comment, detail={"returned_from_phase_id": phase.id})


@login_required
@require_POST
@transaction.atomic
def phase_return_view(request, project_id: int):
    project = get_object_or_404(Project.objects.select_for_update(of=("self",)), pk=project_id)
    phases = list(ProjectPhase.objects.select_for_update(of=("self",)).filter(project=project).order_by("sequence_no", "id"))
    active_phases = [phase for phase in phases if phase.status in ("in_progress", "pending_approval", "rejected")]
    if len(active_phases) != 1:
        return HttpResponseBadRequest("現在の工程を特定できません。")
    phase = active_phases[0]
    if not (request.user.is_staff or phase.reviewers.filter(pk=request.user.pk).exists() or project.reviewers.filter(pk=request.user.pk).exists()):
        return HttpResponseForbidden("この工程の確認者ではありません。")
    if not phase.template_phase:
        return HttpResponseBadRequest("現在工程のテンプレート設定がありません。")
    target_phase = phase.template_phase.reject_to_phases.filter(pk=request.POST.get("target_phase_id")).first()
    if not target_phase:
        return HttpResponseBadRequest("テンプレートで許可された戻り先候補を選択してください。")
    _return_to_template_phase(phase=phase, actor=request.user, comment=(request.POST.get("comment") or "").strip(), target_phase=target_phase)
    return redirect("tickets:detail", project_id=project.id)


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
    project_data = payload.get("project") or {}
    path_with_ns = project_data.get("path_with_namespace", "")
    project_slug = path_with_ns.rsplit("/", 1)[-1] if path_with_ns else project_data.get("name", "")
    attrs = payload.get("object_attributes") or {}

    if object_kind == "pipeline":
        project = _get_project_for_gitlab_webhook(project_data, project_slug)
        if not project:
            return JsonResponse({"ignored": True, "reason": "project not found"})
        if attrs.get("ref") == "develop":
            phase = project.phases.select_for_update().filter(
                template_phase__phase_type="coding",
            ).first()
            if not phase or not phase.template_phase_id:
                return JsonResponse({"ignored": True, "reason": "coding phase not found"})

            pipeline_status = attrs.get("status")
            pipeline_id = attrs.get("id")
            commit_sha = attrs.get("sha", "")
            pipeline_url = attrs.get("url", "")
            web_url = project_data.get("web_url", "").rstrip("/")
            if not pipeline_url and web_url and pipeline_id:
                pipeline_url = f"{web_url}/-/pipelines/{pipeline_id}"
            artifact_uri = (
                f"{web_url}/-/pipelines/{pipeline_id}/builds"
                if web_url and pipeline_id
                else pipeline_url
            )

            source_definition = phase.template_phase.output_definitions.filter(
                output_type="source_code",
            ).first()
            if source_definition and commit_sha:
                source_artifact = StageArtifact(
                    stage=phase,
                    output_type="source_code",
                    commit_sha=commit_sha,
                )
                source_artifact.status = (
                    "ready"
                    if source_artifact.is_complete(source_definition.validation_rule)
                    else "draft"
                )
                StageArtifact.objects.update_or_create(
                    stage=phase,
                    output_type="source_code",
                    artifact_role="output",
                    defaults={
                        "commit_sha": commit_sha,
                        "status": source_artifact.status,
                    },
                )

            build_definition = phase.template_phase.output_definitions.filter(
                output_type="build_artifact",
            ).first()
            if build_definition:
                build_artifact = StageArtifact(
                    stage=phase,
                    output_type="build_artifact",
                    commit_sha=commit_sha,
                    pipeline_id=pipeline_id,
                    pipeline_url=pipeline_url,
                    artifact_uri=artifact_uri,
                )
                build_artifact.status = (
                    "ready"
                    if pipeline_status == "success"
                    and build_artifact.is_complete(build_definition.validation_rule)
                    else "invalid"
                    if pipeline_status in ("failed", "canceled")
                    else "draft"
                )
                StageArtifact.objects.update_or_create(
                    stage=phase,
                    output_type="build_artifact",
                    artifact_role="output",
                    defaults={
                        "commit_sha": commit_sha,
                        "pipeline_id": pipeline_id,
                        "pipeline_url": pipeline_url,
                        "artifact_uri": artifact_uri,
                        "status": build_artifact.status,
                    },
                )
            return JsonResponse({"ok": True})

        if attrs.get("ref") != "main":
            return JsonResponse({"ignored": True, "reason": "not main pipeline"})
        mr = MergeRequestTracking.objects.select_for_update().filter(project=project, purpose="develop_to_main").order_by("-id").first()
        if not mr:
            return JsonResponse({"ignored": True, "reason": "no fork_main output"})
        pipeline_status = attrs.get("status")
        pipeline_id = attrs.get("id")
        web_url = project_data.get("web_url", "").rstrip("/")
        mr.pipeline_id = pipeline_id
        if web_url and pipeline_id:
            mr.pipeline_url = f"{web_url}/-/pipelines/{pipeline_id}"
            mr.artifact_uri = f"{web_url}/-/pipelines/{pipeline_id}/builds"
        if pipeline_status == "success":
            mr.status = "merged"
            mr.head_commit_sha = attrs.get("sha", "")
            mr.save(update_fields=["pipeline_id", "pipeline_url", "artifact_uri", "head_commit_sha", "status"])
            project.status = "completed"
            project.save(update_fields=["status"])
        elif pipeline_status == "failed":
            mr.status = "failed"
            mr.save(update_fields=["pipeline_id", "pipeline_url", "artifact_uri", "status"])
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
        and action in ("open", "reopen", "update", "close", "merge")
    ):
        project = _get_project_for_gitlab_webhook(project_data, project_slug)
        if not project:
            return JsonResponse({"ignored": True, "reason": "project not found"})
        phase = project.phases.filter(template_phase__phase_type="coding").first()
        last_commit = attrs.get("last_commit") or {}
        commit_sha = (
            last_commit.get("id", "")
            if isinstance(last_commit, dict)
            else ""
        ) or attrs.get("last_commit_sha", "") or attrs.get("sha", "")
        mr_status = {
            "close": "closed",
            "merge": "merged",
        }.get(action, "opened")
        MergeRequestTracking.objects.update_or_create(
            project=project,
            purpose="develop_to_main",
            mr_iid=attrs["iid"],
            defaults={
                "stage": phase,
                "target_project_id": attrs["target_project_id"],
                "mr_url": attrs.get("url", ""),
                "head_commit_sha": commit_sha,
                "status": mr_status,
                "source_project_id": attrs.get("source_project_id"),
            },
        )
        if phase:
            existing_artifact = StageArtifact.objects.filter(
                stage=phase,
                output_type="mr_develop_to_main",
                artifact_role="output",
            ).first()
            update_artifact = action not in ("close", "merge") or (
                existing_artifact and existing_artifact.mr_iid == attrs["iid"]
            )
        else:
            existing_artifact = None
            update_artifact = False

        if phase and update_artifact:
            definition = (
                phase.template_phase.output_definitions.filter(
                    output_type="mr_develop_to_main",
                ).first()
                if phase.template_phase_id
                else None
            )
            artifact = StageArtifact(
                stage=phase,
                output_type="mr_develop_to_main",
                mr_iid=attrs["iid"],
                mr_url=attrs.get("url", ""),
                target_project_id=attrs["target_project_id"],
                commit_sha=commit_sha,
            )
            artifact.status = "invalid" if action == "close" else (
                "ready"
                if artifact.is_complete(
                    definition.validation_rule if definition else None
                )
                else "draft"
            )
            StageArtifact.objects.update_or_create(
                stage=phase,
                output_type="mr_develop_to_main",
                artifact_role="output",
                defaults={
                    "mr_iid": artifact.mr_iid,
                    "mr_url": artifact.mr_url,
                    "target_project_id": artifact.target_project_id,
                    "commit_sha": artifact.commit_sha,
                    "status": artifact.status,
                },
            )
            source_definition = phase.template_phase.output_definitions.filter(
                output_type="source_code",
            ).first()
            if source_definition and commit_sha:
                source_artifact = StageArtifact(
                    stage=phase,
                    output_type="source_code",
                    commit_sha=commit_sha,
                )
                source_artifact.status = (
                    "ready"
                    if source_artifact.is_complete(source_definition.validation_rule)
                    else "draft"
                )
                StageArtifact.objects.update_or_create(
                    stage=phase,
                    output_type="source_code",
                    artifact_role="output",
                    defaults={
                        "commit_sha": commit_sha,
                        "status": source_artifact.status,
                    },
                )
        return JsonResponse({"ok": True})

    if source_branch == "main" and target_branch == "develop" and attrs.get("source_project_id") != attrs.get("target_project_id") and action in ("open", "reopen", "merge"):
        source = attrs.get("source") or {}
        src_path = source.get("path_with_namespace", "")
        src_slug = src_path.rsplit("/", 1)[-1] if src_path else source.get("name", "")
        project = _get_project_for_gitlab_webhook(
            source,
            src_slug,
        )
        if not project:
            return JsonResponse({"ignored": True, "reason": "source project not found"})
        MergeRequestTracking.objects.update_or_create(
            project=project,
            purpose="upstream_develop",
            mr_iid=attrs["iid"],
            defaults={"target_project_id": attrs["target_project_id"], "mr_url": attrs.get("url", ""), "status": "merged" if action == "merge" else "opened", "source_project_id": attrs.get("source_project_id")},
        )
        return JsonResponse({"ok": True})

    return JsonResponse({"ignored": True, "reason": "not target MR event"})


@login_required
@require_POST
@transaction.atomic
def approve_fork_main_view(request, output_id: int):
    mr = get_object_or_404(
        MergeRequestTracking.objects.select_for_update().select_related("project"),
        pk=output_id,
        purpose="develop_to_main",
    )
    if not mr.project.reviewers.filter(pk=request.user.pk).exists():
        return HttpResponseForbidden("この案件の確認者ではありません。")
    mr.approved_by = request.user
    mr.approved_at = timezone.now()
    mr.status = "approved"
    mr.save(update_fields=["approved_by", "approved_at", "status"])
    enqueue_merge_and_build_fork_main(mr)
    return redirect("tickets:detail", project_id=mr.project_id)


@csrf_exempt
@require_POST
@transaction.atomic
def internal_fork_completed_view(request, project_id: int):
    expected = os.environ.get("GITLAB_WEBHOOK_SECRET", "")
    received = request.headers.get("X-Internal-Token", "")
    if not expected or not hmac.compare_digest(expected, received):
        return HttpResponseForbidden("Invalid internal token")
    project = get_object_or_404(Project.objects.select_for_update(), pk=project_id)
    payload = json.loads(request.body.decode("utf-8"))
    project.forked_project_id = payload.get("forked_project_id")
    project.forked_url = payload.get("forked_url", "")
    project.base_commit_sha = payload.get("base_commit_sha", "")
    project.save(update_fields=["forked_project_id", "forked_url", "base_commit_sha"])
    return JsonResponse({"ok": True})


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
def upstream_repository_create_view(request):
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
def upstream_repository_edit_view(request, repo_id: int):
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
            saved_input_formsets = []
            for phase in template.phases.all():
                prefix = f"outputs_{phase.pk}"
                output_formset = ProcessTemplatePhaseOutputFormSet(
                    request.POST,
                    instance=phase,
                    prefix=prefix,
                )
                saved_output_formsets.append(output_formset)
                input_prefix = f"inputs_{phase.pk}"
                if f"{input_prefix}-TOTAL_FORMS" in request.POST:
                    input_formset = ProcessTemplatePhaseInputFormSet(
                        request.POST,
                        instance=phase,
                        prefix=input_prefix,
                    )
                    saved_input_formsets.append(input_formset)

            if (
                all(output_formset.is_valid() for output_formset in saved_output_formsets)
                and all(input_formset.is_valid() for input_formset in saved_input_formsets)
            ):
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
                for input_formset in saved_input_formsets:
                    phase = input_formset.instance
                    desired_inputs = {}
                    for form in input_formset.forms:
                        cleaned_data = form.cleaned_data
                        if not cleaned_data or cleaned_data.get("DELETE"):
                            continue
                        input_type = cleaned_data.get("input_type")
                        if not input_type:
                            continue
                        desired_inputs[input_type] = {
                            "display_name": cleaned_data["display_name"],
                            "is_required": cleaned_data["is_required"],
                            "auto_inherit": cleaned_data["auto_inherit"],
                        }

                    phase.input_definitions.all().delete()
                    for input_type, values in desired_inputs.items():
                        ProcessTemplatePhaseInput.objects.create(
                            template_phase=phase,
                            input_type=input_type,
                            **values,
                        )
                return redirect("tickets:manage")
            phase_output_formsets = saved_output_formsets
            phase_input_formsets = saved_input_formsets
        else:
            phase_output_formsets = [
                ProcessTemplatePhaseOutputFormSet(
                    request.POST,
                    instance=phase,
                    prefix=f"outputs_{phase.pk}",
                )
                for phase in template.phases.all()
            ]
            phase_input_formsets = [
                ProcessTemplatePhaseInputFormSet(
                    request.POST,
                    instance=phase,
                    prefix=f"inputs_{phase.pk}",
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
        phase_input_formsets = [
            ProcessTemplatePhaseInputFormSet(
                instance=phase,
                prefix=f"inputs_{phase.pk}",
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
            "phase_input_formsets": phase_input_formsets,
            "template": template,
            "is_edit": True,
        },
    )
