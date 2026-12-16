# The checks of arr, in one place for CI and for a laptop:
#
#   docker build --target check .
#   docker build --target check --build-arg PYTHON_IMAGE=python:3.9-slim .   # oldest Python
#
# Everything runs inside the build: ruff, shellcheck, the tests, and `docker compose config`
# on the generated compose files (the docker CLI and compose plugin come from the official
# docker image; no Docker daemon is needed for that).

ARG PYTHON_IMAGE=python:3.13-slim
ARG DOCKER_CLI_IMAGE=docker:29-cli

FROM ${DOCKER_CLI_IMAGE} AS dockercli

FROM ${PYTHON_IMAGE} AS check
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-compose \
    /usr/local/libexec/docker/cli-plugins/docker-compose
# ruff is pinned: a new release may format differently and fail `ruff format --check`.
RUN pip install --no-cache-dir "pytest>=8" "ruff==0.17.7" "shellcheck-py>=0.10"
WORKDIR /src
COPY . .
RUN docker compose version \
    && ruff check src tests \
    && ruff format --check src tests \
    && shellcheck -x install.sh \
    && python -m pytest -p no:cacheprovider
