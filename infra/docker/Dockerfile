# python:3.12-slim-bookworm
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app

FROM base AS deps
COPY --from=ghcr.io/astral-sh/uv:0.12.3@sha256:2d890623d310b57771ce840f0da5eed5fc6d657da05ffaa45d82797b53fa3abc /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM base AS runtime
# the base image lags behind Debian's security updates, and CI publishes no image that misses a released one
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --create-home app
COPY --from=deps /app/.venv /app/.venv
COPY LICENSE NOTICE ./
COPY anveshak ./anveshak
COPY migrations ./migrations
COPY alembic.ini ./
COPY config ./config
COPY prompts ./prompts
# only the list of model files: the files themselves are mounted at /models
COPY models/manifest.json ./models/manifest.json
# the figures `/v1/trust` shows; the evals themselves stay out of the image
COPY evals/reports/scoreboard.json ./evals/reports/scoreboard.json
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app MODEL_DIR=/models
# the commit this image was built from: /healthz reports it, and the host's deploy script reads it
ARG APP_TAG=dev
ENV APP_TAG=$APP_TAG
USER app
EXPOSE 8000
# for the api; a service that serves nothing on 8000 turns this off in its compose file
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
# one worker: scale with more containers (request metrics are counted per process)
CMD ["uvicorn", "anveshak.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
