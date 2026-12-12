# Platform panels image `platform-panels` (INFRA_V2_CONTRACTS section 1): waf-panel, infra-admin,
# infra-status, event-sink, waf-publisher and panels-migrate all run from this one image with
# different commands (set in infra/compose.yml). Build from the REPOSITORY ROOT:
#   docker build -f panels/Dockerfile -t platform-panels:<tag> .
# or `docker compose -f infra/compose.yml build panels-migrate`.
# Only panels/ is copied; the root .dockerignore keeps secrets, .env, data, tests and caches out of
# the context. No secret is ever passed at build time: every credential is a runtime
# /run/secrets/<name> file named by a *_FILE variable.
# Same base as the Delivery Hub image (root Dockerfile); check https://hub.docker.com/_/python before
# bumping (update the tag and the digest together). Digest-pinned 2026-12-12. Note: infra/test/run.sh
# overrides PYTHON_IMAGE with a tag for the v2test build, so this digest applies to direct/production builds.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3

# ---------------------------------------------------------------- build: dependencies into a venv
FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN python -m venv /opt/venv
COPY panels/requirements.txt /tmp/requirements.txt
# Binary wheels only for the compiled dependencies (psycopg2-binary, cryptography): no compiler in
# the image, a missing wheel fails the build instead of silently compiling.
RUN /opt/venv/bin/pip install --only-binary=psycopg2-binary,cryptography -r /tmp/requirements.txt

# ---------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
# HOME=/tmp: the root filesystem is read-only and /tmp is the only writable path (tmpfs);
# gunicorn and other libraries write small state files under $HOME.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PATH=/opt/venv/bin:$PATH \
    HOME=/tmp

RUN groupadd --system --gid 10001 panels \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /tmp \
      --shell /usr/sbin/nologin panels

COPY --from=build /opt/venv /opt/venv
WORKDIR /app
# Code owned by root and not writable by the runtime user (read-only root filesystem in Compose as
# well). Byte-compiled at build time so nothing needs to be written at runtime.
COPY panels ./panels
RUN python -m compileall -q /app/panels

USER 10001:10001
EXPOSE 8000
# Healthchecks are defined per service in infra/compose.yml (HTTP /healthz or the heartbeat file).
HEALTHCHECK NONE
CMD ["gunicorn", "--config", "/app/panels/gunicorn.conf.py", "panels.waf_panel.wsgi:app"]
