from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from .forms import TicketAssigneesForm, TicketCreateForm
from .models import Ticket
from .tasks import enqueue_dev_clones, enqueue_gitlab_fork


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