import os
from celery import Celery
from django.db import transaction
from passlib.hash import sha512_crypt

celery_app = Celery(broker=os.environ["CELERY_BROKER_URL"])


def enqueue_dev_user(user, raw_password: str) -> None:
    username = user.username
    hashed_password = sha512_crypt.hash(raw_password)

    def _send() -> None:
        celery_app.send_task(
            "create_dev_user",
            kwargs={
                "username": username,
                "hashed_password": hashed_password
            }
        )

    transaction.on_commit(_send)
