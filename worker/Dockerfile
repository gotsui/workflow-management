FROM python:3.15.3

ARG UID=1000
ARG GID=1000

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    ANSIBLE_HOST_KEY_CHECKING=False

RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-client \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -g "${GID}" app \
    && useradd -m -u "${UID}" -g "${GID}" -s /bin/bash app

WORKDIR /app
RUN pip install --no-cache-dir "celery[redis]" ansible ansible-runner

COPY --chown=app:app . .
RUN chown -R app:app /app

USER app
