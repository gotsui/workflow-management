FROM python:3.15.3

RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-server \
    sudo \
    git \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /var/run/sshd

CMD ["sh", "-c", "mkdir -p /root/.ssh && chmod 700 /root/.ssh && cp /tmp/ansible_key.pub /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys && exec /usr/sbin/sshd -D"]
