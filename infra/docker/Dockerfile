# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
WORKDIR /app

FROM base AS deps
COPY --from=ghcr.io/astral-sh/uv:0.12.3 /uv /bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM base AS runtime
RUN useradd --system --uid 10001 --create-home app
COPY --from=deps /app/.venv /app/.venv
COPY anveshak ./anveshak
COPY migrations ./migrations
COPY alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app
USER app
EXPOSE 8000
# one worker: scale with more containers (request metrics are counted per process)
CMD ["uvicorn", "anveshak.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
