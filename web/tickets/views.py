import hmac
import json
import os
import re
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .forms import (
    TicketAssigneesForm,
    TicketCreateForm,
    TicketReviewersForm,
    UpstreamRepositoryForm,
)
from .models import Ticket, TicketOutput, UpstreamRepository
from .tasks import enqueue_dev_clones, enqueue_gitlab_fork, enqueue_merge_and_build_fork_main


TICKET_PATH_RE = re.compile(r"^ticket-(\d+)$")


@login_required
def ticket_list_view(request):
    tickets = (
        Ticket.objects.select_related("reporter", "upstream_repo")
        .prefetch_related("assignees", "outputs")
        .all()
    )
    return render(request, "tickets/list.html", {"tickets": tickets})


@login_required
@transaction.atomic
def ticket_create_view(request):
    if request.method == "POST":
        form = TicketCreateForm(request.POST)
        if form.is_valid():
            ticket = form.save(commit=False)
            ticket.reporter = request.user
            ticket.save()
            form.save_m2m()
            enqueue_gitlab_fork(ticket)
            return redirect("tickets:list")
    else:
        form = TicketCreateForm()

    return render(request, "tickets/create.html", {"form": form})


@login_required
def ticket_detail_view(request, ticket_id: int):
    ticket = get_object_or_404(
        Ticket.objects.select_related("reporter", "upstream_repo").prefetch_related(
            "assignees",
            "reviewers",
            "outputs",
        ),
        pk=ticket_id,
    )
    outputs = ticket.outputs.order_by("id")
    is_reviewer = ticket.reviewers.filter(pk=request.user.pk).exists()
    return render(
        request,
        "tickets/detail.html",
        {
            "ticket": ticket,
            "outputs": outputs,
            "is_reviewer": is_reviewer,
        },
    )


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
def upstream_repo_list_view(request):
    repos = UpstreamRepository.objects.all()
    return render(request, "tickets/upstream_repo_list.html", {"repos": repos})


@login_required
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