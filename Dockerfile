# syntax=docker/dockerfile:1
# Senko images (built by docker-compose.yml):
#   --target api     senko-api     API + web UI on 8080, starts one worker per run
#   --target worker  senko-worker  runs one scan (the engine), then exits
# The tool sandbox the engine starts for each run is containers/sandbox.Dockerfile.

# ---------------------------------------------------------------------------
# Web app: build the React bundle from source so the image never ships a stale one.
# ---------------------------------------------------------------------------
FROM node:22-slim AS web
WORKDIR /build/frontend
COPY senko/web/frontend/package.json senko/web/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY senko/web/frontend/ ./
RUN npm run build

# ---------------------------------------------------------------------------
# Shared Python base: locked dependencies, then the Senko + engine source.
# The project itself is not installed as a wheel (that would compile the Go TUI,
# which headless runs never use); /app is on PYTHONPATH instead.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS base
ARG UV_VERSION=0.11.32
RUN pip install --no-cache-dir "uv==${UV_VERSION}"
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    STRIX_TELEMETRY=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY LICENSE NOTICE README.md ACCEPTABLE_USE.md ./
COPY strix ./strix
COPY senko ./senko
COPY --from=web /build/static ./senko/web/static
RUN printf '#!/bin/sh\nexec python -c "from strix.interface.main import main; main()" "$@"\n' \
      > /usr/local/bin/senko && chmod +x /usr/local/bin/senko
LABEL org.opencontainers.image.vendor="Kaolat" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/themorajr/senko" \
      org.opencontainers.image.description="Senko AI pentest platform (modified from Strix by Kaolat)"

# ---------------------------------------------------------------------------
# Worker: one container per run. The API sets the command; it talks to Docker
# (mounted socket) to start the run's tool sandbox.
# ---------------------------------------------------------------------------
FROM base AS worker
LABEL org.opencontainers.image.title="senko-worker"
# The engine checks for the docker CLI before it starts the sandbox (it then
# uses the Docker API through the mounted socket).
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
CMD ["senko", "--help"]

# ---------------------------------------------------------------------------
# API + web UI.
# ---------------------------------------------------------------------------
FROM base AS api
LABEL org.opencontainers.image.title="senko-api"
ENV SENKO_HOST=0.0.0.0 \
    SENKO_PORT=8080 \
    SENKO_DATA_DIR=/data \
    SENKO_LAUNCHER=docker
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"
CMD ["senko", "serve"]
