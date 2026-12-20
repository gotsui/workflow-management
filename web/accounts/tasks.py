import os
from celery import Celery
from django.db import transaction

celery_app = Celery(broker=os.environ["CELERY_BROKER_URL"])


def enqueue_dev_user(user) -> None:
    username = user.username

    def _send() -> None:
        celery_app.send_task(
            "create_dev_user",
            kwargs={
                "username": username,
            },
        )

    transaction.on_commit(_send)
