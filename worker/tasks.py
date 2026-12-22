import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from celery import Celery
from celery.schedules import crontab
from datetime import datetime
from zoneinfo import ZoneInfo
import ansible_runner

app = Celery("tasks", broker=os.environ["CELERY_BROKER_URL"])
app.conf.timezone = "Asia/Tokyo"
app.conf.beat_schedule = {
    "daily-git-snapshot-1900": {
        "task": "daily_git_snapshot",
        "schedule": crontab(hour=19, minute=0),
    },
}

WEBHOOK_URL = "http://web:8000/tickets/webhooks/gitlab/"


def _gitlab_request(method: str, path: str, body: dict | None = None):
    base_url = os.environ["GITLAB_INTERNAL_URL"].rstrip("/")
    token = os.environ["GITLAB_TOKEN"]
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        f"{base_url}/api/v4{path}",
        data=data,
        headers={
            "PRIVATE-TOKEN": token,
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitLab API error ({e.code}): {detail}") from e


def wait_for_fork_ready(fork_project_id: int, timeout: int = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        project = _gitlab_request("GET", f"/projects/{fork_project_id}")
        status = project.get("import_status")
        if status in ("finished", "none", None):
            return
        if status == "failed":
            raise RuntimeError(
                f"GitLab fork import failed: {project.get('import_error')}"
            )
        time.sleep(1)
    raise TimeoutError(f"GitLab fork import timed out: project {fork_project_id}")


def ensure_develop_branch(fork_project_id: int) -> None:
    for attempt in range(5):
        try:
            _gitlab_request(
                "POST",
                f"/projects/{fork_project_id}/repository/branches",
                {
                    "branch": "develop",
                    "ref": "main",
                },
            )
            return
        except RuntimeError as e:
            msg = str(e)
            if "Branch already exists" in msg:
                return
            if "(404)" in msg and attempt < 4:
                time.sleep(1)
                continue
            raise


def ensure_project_webhook(fork_project_id: int) -> None:
    webhook_secret = os.environ["GITLAB_WEBHOOK_SECRET"]
    existing = _gitlab_request("GET", f"/projects/{fork_project_id}/hooks")
    if any(hook.get("url") == WEBHOOK_URL for hook in existing):
        return

    _gitlab_request(
        "POST",
        f"/projects/{fork_project_id}/hooks",
        {
            "url": WEBHOOK_URL,
            "token": webhook_secret,
            "merge_requests_events": True,
            "push_events": False,
            "enable_ssl_verification": False,
            "pipeline_events": True,
        },
    )


def notify_web_fork_completed(
    ticket_id: int,
    forked_project_id: int,
    forked_url: str,
    base_commit_sha: str,
) -> None:
    secret = os.environ["GITLAB_WEBHOOK_SECRET"]
    browser_url = forked_url.replace("http://localhost/gitlab", "http://localhost:40080/gitlab", 1)
    req = urllib.request.Request(
        f"http://web:8000/tickets/internal/{ticket_id}/fork-completed/",
        data=json.dumps(
            {
                "forked_project_id": forked_project_id,
                "forked_url": browser_url,
                "base_commit_sha": base_commit_sha,
            }
        ).encode("utf-8"),
        headers={
            "X-Internal-Token": secret,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


@app.task(name="create_dev_user")
def create_dev_user(username: str, hashed_password: str):
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", username):
        raise ValueError(f"Invalid username: {username}")
    if not hashed_password.startswith("$6$"):
        raise ValueError("Invalid hashed_password format")

    res = ansible_runner.run(
        private_data_dir="/app/project",
        playbook="add_user.yaml",
        extravars={
            "username": username,
            "hashed_password": hashed_password,
        },
    )
    if res.status != "successful":
        raise RuntimeError(f"Ansible failed: {res.status}")
    return {"status": "created", "username": username}


@app.task(name="fork_gitlab_project")
def fork_gitlab_project(
    ticket_id: int,
    source_project: str,
    target_namespace: str,
    target_path: str,
    assignees: list[str] | None = None,
):
    base_url = os.environ["GITLAB_INTERNAL_URL"].rstrip("/")
    token = os.environ["GITLAB_TOKEN"]
    encoded_source = urllib.parse.quote(source_project, safe="")
    url = f"{base_url}/api/v4/projects/{encoded_source}/fork"

    body = {
        "namespace_path": target_namespace,
        "path": target_path,
        "name": target_path,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "PRIVATE-TOKEN": token,
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitLab fork failed ({e.code}): {detail}") from e

    forked_project_id = data["id"]
    wait_for_fork_ready(forked_project_id)
    ensure_develop_branch(forked_project_id)
    ensure_project_webhook(forked_project_id)

    dev_branch = _gitlab_request("GET", f"/projects/{forked_project_id}/repository/branches/develop")
    base_commit_sha = (dev_branch.get("commit") or {}).get("id", "")
    notify_web_fork_completed(
        ticket_id=ticket_id,
        forked_project_id=forked_project_id,
        forked_url=data.get("web_url", ""),
        base_commit_sha=base_commit_sha,
    )

    for assignee in assignees or []:
        clone_fork_to_dev.delay(
            ticket_id=ticket_id,
            assignee=assignee,
            target_namespace=target_namespace,
        )

    return {
        "ticket_id": ticket_id,
        "forked_project_id": data.get("id"),
        "web_url": data.get("web_url"),
        "assignees": assignees or [],
    }


@app.task(name="clone_fork_to_dev")
def clone_fork_to_dev(
    ticket_id: int,
    assignee: str,
    target_namespace: str,
):
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", assignee):
        raise ValueError(f"Invalid assignee: {assignee}")

    base_url = os.environ["GITLAB_INTERNAL_URL"].rstrip("/")
    token = os.environ["GITLAB_TOKEN"]
    repo_path = f"{target_namespace.strip('/')}/ticket-{ticket_id}.git"
    authed_url = base_url.replace("://", f"://oauth2:{token}@", 1) + f"/{repo_path}"

    res = ansible_runner.run(
        private_data_dir="/app/project",
        playbook="clone_repo.yaml",
        extravars={
            "ticket_id": ticket_id,
            "assignee": assignee,
            "clone_url": authed_url,
        },
    )
    if res.status != "successful":
        raise RuntimeError(f"Ansible clone failed: {res.status}")
    return {"status": "cloned", "ticket_id": ticket_id, "assignee": assignee}


@app.task(name="merge_and_build_fork_main")
def merge_and_build_fork_main(project_id: int, mr_iid: int):
    _gitlab_request(
        "PUT",
        f"/projects/{project_id}/merge_requests/{mr_iid}/merge",
        {"should_remove_source_branch": False},
    )
    try:
        pipeline = _gitlab_request(
            "POST",
            f"/projects/{project_id}/pipeline",
            {"ref": "main"},
        )
        return {"pipeline_id": pipeline.get("id"), "web_url": pipeline.get("web_url")}
    except RuntimeError as e:
        if "Missing CI config file" in str(e):
            return {"pipeline_id": None, "skipped": "no .gitlab-ci.yml"}
        raise


@app.task(name="daily_git_snapshot")
def daily_git_snapshot(snapshot_date: str | None = None):
    target_date = snapshot_date or datetime.now(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d")
    res = ansible_runner.run(
        private_data_dir="/app/project",
        playbook="daily_snapshot.yaml",
        extravars={"snapshot_date": target_date},
    )
    if res.status != "successful":
        raise RuntimeError(f"Ansible daily snapshot failed: {res.status}")
    return {"status": "ok", "snapshot_date": target_date}