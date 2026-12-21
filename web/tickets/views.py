import hmac
import json
import os
import re
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from .forms import TicketAssigneesForm, TicketCreateForm
from .models import Ticket, TicketOutput
from .tasks import enqueue_dev_clones, enqueue_gitlab_fork


TICKET_PATH_RE = re.compile(r"^ticket-(\d+)$")


@login_required
def ticket_list_view(request):
    tickets = Ticket.objects.select_related("reporter").prefetch_related("assignees").all()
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


@csrf_exempt
@require_POST
@transaction.atomic
def gitlab_webhook_view(request):
    expected = os.environ.get("GITLAB_WEBHOOK_SECRET", "")
    received = request.headers.get("X-Gitlab-Token", "")
    if not expected or not hmac.compare_digest(expected, received):
        return HttpResponseForbidden("Invalid webhook token")

    payload = json.loads(request.body.decode("utf-8"))
    if payload.get("object_kind") != "merge_request":
        return JsonResponse({"ignored": True})

    project = payload.get("project") or {}
    path_with_ns = project.get("path_with_namespace", "")
    project_slug = path_with_ns.rsplit("/", 1)[-1] if path_with_ns else project.get("name", "")
    match = TICKET_PATH_RE.match(project_slug)
    if not match:
        return JsonResponse({"ignored": True})

    attrs = payload.get("object_attributes") or {}
    action = attrs.get("action")
    source_branch = attrs.get("source_branch", "")
    target_branch = attrs.get("target_branch", "")

    if (
        source_branch == "develop"
        and target_branch == "main"
        and attrs.get("source_project_id") == attrs.get("target_project_id")
    ):
        ticket = Ticket.objects.select_for_update().get(pk=int(match.group(1)))
        defaults = {
            "target_project_id": attrs["target_project_id"],
            "mr_url": attrs.get("url", ""),
        }
        if action in ("open", "reopen"):
            defaults["status"] = "pending_approval"

        TicketOutput.objects.update_or_create(
            ticket=ticket,
            stage="fork_main",
            mr_iid=attrs["iid"],
            defaults=defaults,
        )

    return JsonResponse({"ok": True})