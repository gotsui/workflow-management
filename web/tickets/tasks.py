import os
import urllib.parse
from celery import Celery
from django.db import transaction
from .models import MergeRequestTracking, Project

celery_app = Celery(broker=os.environ["CELERY_BROKER_URL"])


def enqueue_gitlab_fork(project: Project) -> None:
    assignee_usernames = list(
        project.assignees.order_by("id").values_list("username", flat=True)
    )
    payload = {
        "project_id": project.id,
        "source_project": str(project.upstream_repository.gitlab_project_id),
        "target_namespace": project.target_namespace.strip().strip("/"),
        "target_path": f"ticket-{project.id}",
        "assignees": assignee_usernames,
    }

    transaction.on_commit(
        lambda: celery_app.send_task("fork_gitlab_project", kwargs=payload)
    )

def enqueue_dev_clones(project: Project, usernames: list[str]) -> None:
    target_namespace = project.target_namespace.strip().strip("/")

    def _send() -> None:
        for username in usernames:
            celery_app.send_task(
                "clone_fork_to_dev",
                kwargs={
                    "project_id": project.id,
                    "assignee": username,
                    "target_namespace": target_namespace,
                },
            )

    if usernames:
        transaction.on_commit(_send)


def enqueue_create_upstream_mr(project: Project) -> None:
    fork_target = (
        project.forked_project_id
        if project.forked_project_id
        else urllib.parse.quote(
            f"{project.target_namespace.strip('/')}/ticket-{project.id}",
            safe="",
        )
    )
    transaction.on_commit(
        lambda: celery_app.send_task(
            "create_upstream_mr",
            kwargs={
                "project_id": project.id,
                "source_project_id": project.upstream_repository.gitlab_project_id,
                "fork_project_id": fork_target,
                "target_branch": "develop",
            },
        )
    )


def enqueue_merge_and_build_fork_main(output) -> None:
    project_id = output.target_project_id
    mr_iid = output.mr_iid
    transaction.on_commit(
        lambda: celery_app.send_task(
            "merge_and_build_fork_main",
            kwargs={
                "project_id": project_id,
                "mr_iid": mr_iid,
            },
        )
    )