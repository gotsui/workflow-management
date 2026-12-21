import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from celery import Celery
import ansible_runner

app = Celery("tasks", broker=os.environ["CELERY_BROKER_URL"])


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

    return {
        "ticket_id": ticket_id,
        "forked_project_id": data.get("id"),
        "web_url": data.get("web_url"),
    }