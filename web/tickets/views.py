from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from .forms import TicketCreateForm
from .models import Ticket
from .tasks import enqueue_gitlab_fork


@login_required
def ticket_list_view(request):
    tickets = Ticket.objects.select_related("reporter").all()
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
            enqueue_gitlab_fork(ticket)
            return redirect("tickets:list")
    else:
        form = TicketCreateForm()

    return render(request, "tickets/create.html", {"form": form})
