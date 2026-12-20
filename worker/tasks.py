import os
import re
from celery import Celery
import ansible_runner

app = Celery("tasks", broker=os.environ["CELERY_BROKER_URL"])


@app.task(name="create_dev_user")
def create_dev_user(username: str):
    if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", username):
        raise ValueError(f"Invalid username: {username}")

    res = ansible_runner.run(
        private_data_dir="/app/project",
        playbook="add_user.yaml",
        extravars={
            "username": username,
        },
    )
    if res.status != "successful":
        raise RuntimeError(f"Ansible failed: {res.status}")
    return {"status": "created", "username": username}
