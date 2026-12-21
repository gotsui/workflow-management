import os
from celery import Celery
from django.db import transaction

celery_app = Celery(broker=os.environ["CELERY_BROKER_URL"])


def enqueue_gitlab_fork(ticket: Ticket) -> None:
    payload = {
        "ticket_id": ticket.id,
        "source_project": str(ticket.source_project_id),
        "target_namespace": ticket.target_namespace.strip().strip("/"),
        "target_path": f"ticket-{ticket.id}",
    }

    transaction.on_commit(
        lambda: celery_app.send_task("fork_gitlab_project", kwargs=payload)
    )
