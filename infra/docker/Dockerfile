# python:3.12-slim-bookworm
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app

FROM base AS deps
COPY --from=ghcr.io/astral-sh/uv:0.12.3@sha256:2d890623d310b57771ce840f0da5eed5fc6d657da05ffaa45d82797b53fa3abc /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM base AS runtime
RUN useradd --system --uid 10001 --create-home app
COPY --from=deps /app/.venv /app/.venv
COPY anveshak ./anveshak
COPY migrations ./migrations
COPY alembic.ini ./
COPY config ./config
COPY prompts ./prompts
# only the list of model files: the files themselves are mounted at /models
COPY models/manifest.json ./models/manifest.json
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app MODEL_DIR=/models
USER app
EXPOSE 8000
# one worker: scale with more containers (request metrics are counted per process)
CMD ["uvicorn", "anveshak.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
