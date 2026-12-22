FROM gitlab/gitlab-runner:v19.7.0

RUN apt-get update && apt-get install -y --no-install-recommends \
    g++ \
    make \
    cmake \
    file \
    python3 \
    && rm -rf /var/lib/apt/lists/*