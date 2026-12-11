# ANVESHAK (अन्वेषक) — Setup Guide: Empty Laptop → Monitored Public Deployment

**Companions:** `BRIEF.md` (plan) · `BLUEPRINT.md` (architecture) · `SPEC.md` (requirements, API, data, configs) · `REVIEW.md` (why v3 looks like this).
**How to use:** do the Parts in order; each ends with **Verify**. The **core path** (Parts 1–10, 12, 13, 15–17, 19) gets you to a public, monitored, backed-up MVP; Parts 11, 14, 18 add depth. Sprint labels S0–S11 match `BRIEF.md` §12.
**Version:** v3 · 2026-12-08

---

# A. Orientation

## A.1 Profiles
| | **L — Local** | **H — Home host (public, default)** | **C — Container platform (optional)** |
|---|---|---|---|
| Use | development | always-on public service at no cash cost | prove a cloud deploy |
| Server | your laptop | spare PC/mini-PC, Ubuntu 24.04 or WSL2 | managed containers |
| Public URL | none | `https://<project>.pages.dev` → proxy → Tailscale Funnel origin | same front door, different `ORIGIN_URL` |
| Accounts | API keys only | + Cloudflare, Tailscale, GitHub | + the platform |

## A.2 Front door
```
Browser ──> https://<project>.pages.dev            Cloudflare Pages: static SPA (PWA)
              │ /v1/*  /mcp  /healthz  /s/*
              ▼ Pages Function proxy: adds X-Origin-Auth + X-Client-IP, streams SSE
           https://<host>.<tailnet>.ts.net          Tailscale Funnel (public HTTPS, no open ports)
              ▼
           Caddy :8080 (403 without the secret) ──> api replicas
           admin app :8081 and Grafana are NEVER public (tailnet only)
```

## A.3 Cost guard
Create only the accounts in Part 2 (none needs a card). Keep billing unlinked on LLM consoles and Google Cloud. Cloudflare's free plan fails requests instead of billing; Tavily/Exa stop serving when credits end. Not free: a custom domain (not needed), electricity and internet for the host.

## A.4 Checklist
- [ ] P1–P4 tools, accounts, repo, secrets
- [ ] P5–P6 stack healthy; roles, migrations, RLS tests green
- [ ] P7–P8 models exported; smoke tests pass
- [ ] P9–P10 SPA + proxy work; providers and quotas measured
- [ ] P12–P13 alerts reach Telegram; B0 recorded; attack suite runs
- [ ] P15–P17 CI green; public URL works; backup + **restore drill passed**
- [ ] P19 go-live checklist; rollback rehearsed
- [ ] (Tier 2) P11, P14, P18 seeding at scale, ML jobs, load tests

# 1. Workstation setup

## 1.1 Requirements
Ubuntu 24.04 (native or WSL2 on Windows 11) or macOS; 16 GB RAM recommended (8 GB works without Grafana); ≥ 40 GB free disk. The host that runs production can be the same machine or a separate one.

## 1.2 Windows (WSL2)
`wsl --install -d Ubuntu-24.04`; enable systemd (`printf '[boot]
systemd=true
' | sudo tee /etc/wsl.conf`, then `wsl --shutdown`); keep the repo inside the Linux filesystem (`~/anveshak`); install Docker Engine inside WSL2 (not Docker Desktop) if you want the firewall rules in Part 16; `git config --global core.autocrlf input`. If WSL2 is also the production host: disable Windows sleep on AC power, set "restart after power failure" in BIOS, and add a logon task that starts the distro.

## 1.3 Base packages
```bash
sudo apt update && sudo apt -y upgrade
sudo apt install -y build-essential git curl wget unzip jq ca-certificates gnupg lsb-release \
  openssl age postgresql-client redis-tools libpq-dev make pipx
pipx ensurepath          # restart the shell afterwards
```
[macOS: `brew install git jq openssl age libpq redis pipx make`; install Docker Desktop.]

## 1.4 Docker Engine + Compose v2
```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker "$USER" && newgrp docker
docker --version && docker compose version && docker run --rm hello-world
```

## 1.5 Python, Node, CLIs
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh            # restart shell
uv python install 3.12
curl -fsSL https://fnm.vercel.app/install | bash           # restart shell
fnm install --lts && fnm default lts-latest && node -v
npm install -g wrangler                                    # Cloudflare Pages CLI
pipx install pre-commit && pipx install semgrep && pipx install pip-audit
curl https://rclone.org/install.sh | sudo bash             # backups
curl -fsSL https://tailscale.com/install.sh | sh           # origin ingress
# k6 (load tests): install via the official instructions at https://grafana.com/docs/k6/latest/set-up/install-k6/
# gitleaks, trivy: install from their official release pages; GitHub CLI (optional): https://cli.github.com/
```

## 1.6 Record versions
```bash
mkdir -p ~/anveshak && cd ~/anveshak
{ date -u; docker --version; docker compose version; uv --version; node -v; git --version; openssl version; age --version; rclone --version | head -1; tailscale version | head -1; } > .toolchain.txt
```
**Verify P1:** `docker run --rm hello-world` works; `uv python list | grep 3.12`; `node -v` ≥ 22; `age --version` prints.

---

# 2. Accounts and keys
Use one dedicated email; store every key in a password manager folder `Anveshak/` immediately; never paste keys into chats, issues or commits.

| # | Account | For | Card | Env var(s) |
|---|---|---|---|---|
| 1 | GitHub | repo, CI, GHCR images | no | — |
| 2 | Cloudflare | Pages + Functions, Turnstile (bot-check), Workers AI | no | `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET`, `CF_ACCOUNT_ID`, `CF_AI_TOKEN` |
| 3 | Tailscale | Funnel origin, private admin/Grafana | no | — |
| 4 | Groq · Google AI Studio (Gemini) · OpenRouter (optional) | LLM tiers | no | `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` |
| 5 | Tavily · Exa | capped live web search | no | `TAVILY_API_KEY`, `EXA_API_KEY` |
| 6 | Google Cloud project (YouTube Data API v3 only) | video metadata | **no billing** | `YOUTUBE_API_KEY` |
| 7 | Podcast Index | podcast directory | no | `PODCAST_INDEX_KEY`, `PODCAST_INDEX_SECRET` |
| 8 | openrouteservice (HeiGIT) | geocoding + directions | no | `ORS_API_KEY`, `ORS_BASE_URL` |
| 9 | Hugging Face | model downloads (build time) | no | `HF_TOKEN` |
| 10 | Google Drive | encrypted backups via rclone | no | rclone remote `gdrive` |
| 11 | Telegram bot | alerts | no | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| 12 | Kaggle (optional lab) | free GPU notebooks | no (phone verification) | `KAGGLE_USERNAME`, `KAGGLE_KEY` — never in the production `.env` |

**Steps for the non-obvious ones**
- **Cloudflare:** copy the Account ID; *Turnstile → Add widget* (hostnames `localhost` now, `<project>.pages.dev` after Part 16; Managed). Local dev may use Cloudflare's documented dummy test keys (site `1x00000000000000000000AA`, secret `1x0000000000000000000000000000000AA`); never in production. *API Tokens*: (a) "Workers AI" template → `CF_AI_TOKEN`; (b) custom token "Cloudflare Pages · Edit" → GitHub secret `CLOUDFLARE_API_TOKEN`.
- **Tailscale:** sign in with Google/GitHub; enable MagicDNS and HTTPS Certificates in *DNS*; allow Funnel for the node when the CLI prompts. The Personal plan is for non-commercial use.
- **LLM keys:** create each in its console (Gemini: new project, never enable billing). Providers whose free tiers may train on prompts are flagged `trains_on_data: true` in `router.yaml`; they only receive public content.
- **YouTube:** console.cloud.google.com → new project → enable *YouTube Data API v3* → API key restricted to that API. Required later: the Privacy page notices and ≤ 30-day storage of API-derived data.
- **openrouteservice:** account.heigit.org → register → request a Standard token. Record the endpoint limits shown on the dashboard. Use the provider's current base URL (hostname is being migrated; set `ORS_BASE_URL`). Attribution text is mandatory: "© openrouteservice.org by HeiGIT | Map data © OpenStreetMap contributors".
- **Telegram:** talk to @BotFather → `/newbot` → token; message your bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` to read your `chat.id`.
- **Key hygiene:** narrowest scope per key; calendar a 90-day rotation; rotate immediately on suspected exposure; `gitleaks` pre-commit (Part 3).

**Verify P2:** every key is in the password manager; no card attached anywhere.
# 3. Repository and tooling (S0)

## 3.1 Create the repo and skeleton
```bash
cd ~ && mkdir -p anveshak && cd anveshak && git init -b main
mkdir -p anveshak/{api,core/{graph,gateway,retrieval/adapters,rerank,intent,cards,guard,sqlagent,ml,geo,tenancy,common},workers,mcp} \
  web lab training/classical serving_bench evals/{datasets,judges,attacks,runners,reports} \
  infra/{docker,caddy,prometheus,grafana/provisioning/{datasources,dashboards},k6,systemd,scripts,postgres/init} \
  migrations/sql prompts config docs models .github/workflows
touch anveshak/__init__.py anveshak/{api,core,workers,mcp}/__init__.py
cp /path/to/BRIEF.md /path/to/BLUEPRINT.md /path/to/SPEC.md /path/to/SETUP.md docs/
gh repo create anveshak --public --source=. --remote=origin   # or create on github.com and `git remote add origin ...`
```
(Public repo keeps GHCR images free; secrets must never be committed.)

## 3.2 `.gitignore`
```bash
cat > .gitignore <<'EOF'
.env
.env.*
!.env.example
*.pem
*.key
.venv/
__pycache__/
*.pyc
node_modules/
web/dist/
web/.dev.vars
models/*
!models/.gitkeep
!models/manifest.json
data/
backups/
.coverage
htmlcov/
.pytest_cache/
.mypy_cache/
.ruff_cache/
EOF
touch models/.gitkeep
```

## 3.3 `pyproject.toml` (pin with `uv lock`)
```toml
[project]
name = "anveshak"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
  "fastapi", "uvicorn[standard]", "sse-starlette", "pydantic>=2", "pydantic-settings", "orjson", "structlog", "pyyaml",
  "sqlalchemy[asyncio]>=2", "asyncpg", "alembic", "psycopg[binary,pool]", "pgvector", "redis>=5", "arq",
  "httpx[http2]", "tenacity", "pyjwt[cryptography]", "python-multipart", "prometheus-client",
  "langgraph", "langgraph-checkpoint-postgres", "fastmcp", "tiktoken", "tokenizers",
  "onnxruntime", "numpy", "scipy", "scikit-learn", "statsmodels", "joblib", "skops", "pandas", "pandera",
  "rapidfuzz", "sqlglot", "trafilatura", "readability-lxml", "selectolax", "pymupdf", "feedparser", "simhash",
]
[dependency-groups]
dev = ["pytest", "pytest-asyncio", "pytest-cov", "hypothesis", "schemathesis", "testcontainers", "respx", "ruff", "mypy", "types-PyYAML", "pre-commit"]
export = ["optimum[onnxruntime]", "torch", "transformers"]
eval = ["garak", "jupyter", "matplotlib"]
[tool.uv]
default-groups = ["dev"]
[tool.ruff]
line-length = 110
[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
```
```bash
uv lock && uv sync && mkdir -p tests && touch tests/__init__.py
```
Runtime has no PyTorch: ONNX Runtime + `tokenizers` serve embedding, re-ranking and scanning; language is detected by script ratio (Devanagari vs Latin), so no language-detection library is needed.

## 3.4 Web package
```bash
cd web && npm create vite@latest . -- --template react-ts       # accept prompts
npm install i18next react-i18next vite-plugin-pwa workbox-window
npm install -D @playwright/test eslint typescript
cd ..
```

## 3.5 `Makefile`
```make
SHELL := /bin/bash
COMPOSE := docker compose --env-file .env -f docker-compose.yml
.PHONY: up down logs ps migrate seed test lint fmt sec models eval-smoke eval-full attack weekly-report backup restore-drill web-dev web-build loadtest dataset

up:            ; $(COMPOSE) up -d --build
down:          ; $(COMPOSE) down
logs:          ; $(COMPOSE) logs -f --tail=100 $(s)
ps:            ; $(COMPOSE) ps
migrate:       ; $(COMPOSE) --profile ops run --rm migrate
seed:          ; $(COMPOSE) run --rm admin python -m anveshak.core.common.seed
test:          ; DB_HOST=localhost REDIS_STATE_HOST=localhost REDIS_CACHE_HOST=localhost uv run pytest -q
lint:          ; uv run ruff check . && uv run ruff format --check . && uv run mypy anveshak
fmt:           ; uv run ruff format . && uv run ruff check --fix .
sec:           ; gitleaks detect --no-banner && uv run pip-audit && semgrep --config auto --error anveshak
models:        ; bash infra/scripts/export_models.sh
eval-smoke:    ; uv run python -m evals.runners.run --suite smoke
eval-full:     ; uv run python -m evals.runners.run --suite full
attack:        ; $(COMPOSE) --profile eval up -d attack-site && uv run python -m evals.runners.run --suite security
weekly-report: ; uv run python -m evals.reports.weekly
backup:        ; bash infra/scripts/backup.sh
restore-drill: ; bash infra/scripts/restore_drill.sh
web-dev:       ; cd web && npm run dev
web-build:     ; cd web && npm run build
loadtest:      ; k6 run infra/k6/search.js
```

## 3.6 Pre-commit
```bash
cat > .pre-commit-config.yaml <<'EOF'
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.8.0            # pin to the current release
    hooks: [{id: ruff, args: [--fix]}, {id: ruff-format}]
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.21.2           # pin to the current release
    hooks: [{id: gitleaks}]
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v5.0.0
    hooks: [{id: check-yaml}, {id: end-of-file-fixer}, {id: trailing-whitespace}, {id: check-added-large-files, args: ["--maxkb=800"]}]
EOF
pre-commit install && pre-commit run --all-files
git add -A && git commit -m "chore: skeleton"
```
**Verify P3:** `uv run python -c "import fastapi, onnxruntime, sqlglot"` succeeds; `pre-commit run --all-files` passes; `git log` shows the commit.

---

# 4. Configuration and secrets (S0)

## 4.1 `.env.example`
```bash
cat > .env.example <<'EOF'
# ---- app ----
GHCR_OWNER=local
APP_TAG=dev
APP_NAME=Anveshak
ENV=dev
LOG_LEVEL=INFO
PUBLIC_BASE_URL=http://localhost:8080
ORIGIN_AUTH_SECRET=
ENFORCE_ORIGIN_AUTH=false
ADMIN_TOKEN=
ML_MODE=inprocess
ML_URL=http://ml:8100
LIVE_WEB_DAILY_CAP=40
TRIP_DAILY_CAP=300
# ---- database / redis (URLs are assembled from parts) ----
DB_HOST=postgres
DB_PORT=5432
DB_NAME=anveshak
PG_SUPERUSER_PASSWORD=
ANV_OWNER_PASSWORD=
ANV_APP_PASSWORD=
ANV_PUB_RO_PASSWORD=
ANV_MAINT_PASSWORD=
ANV_MONITOR_PASSWORD=
REDIS_STATE_HOST=redis-state
REDIS_CACHE_HOST=redis-cache
REDIS_PASSWORD=
# ---- sessions / security ----
JWT_PRIVATE_KEY_B64=
JWT_PUBLIC_KEY_B64=
JWT_KID=k1
IP_HASH_SECRET=
CANARY_TOKEN_SEED=
TURNSTILE_SITE_KEY=1x00000000000000000000AA
TURNSTILE_SECRET=1x0000000000000000000000000000000AA
# ---- LLM providers ----
GROQ_API_KEY=
GEMINI_API_KEY=
CF_ACCOUNT_ID=
CF_AI_TOKEN=
OPENROUTER_API_KEY=
LLAMA_URL=
ROUTER_CONFIG_PATH=config/router.yaml
# ---- search / content ----
TAVILY_API_KEY=
EXA_API_KEY=
YOUTUBE_API_KEY=
PODCAST_INDEX_KEY=
PODCAST_INDEX_SECRET=
FETCH_USER_AGENT=AnveshakBot/1.0 (+https://<project>.pages.dev/bot)
# ---- geo ----
ORS_API_KEY=
ORS_BASE_URL=https://api.openrouteservice.org
GEO_DEFAULT_COUNTRY=IN
NOMINATIM_USER_AGENT=Anveshak/1.0 (contact: you@example.com)
# ---- models ----
MODEL_DIR=/models
# ---- ops ----
GRAFANA_ADMIN_PASSWORD=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
BACKUP_RCLONE_REMOTE=gdrive
BACKUP_AGE_PUBLIC_KEY=
EOF
```

## 4.2 Generate secrets (`infra/scripts/gen_secrets.sh`)
```bash
cat > infra/scripts/gen_secrets.sh <<'EOF'
#!/usr/bin/env bash
# Linux/WSL2. Creates .env from .env.example and fills every generated secret.
set -euo pipefail
cd "$(dirname "$0")/../.."
[ -f .env ] || cp .env.example .env
rand() { openssl rand -hex "${1:-24}"; }
setkv() { local k="$1" v="$2"; if grep -q "^${k}=" .env; then sed -i "s|^${k}=.*|${k}=${v}|" .env; else echo "${k}=${v}" >> .env; fi; }
for k in PG_SUPERUSER_PASSWORD ANV_OWNER_PASSWORD ANV_APP_PASSWORD ANV_PUB_RO_PASSWORD ANV_MAINT_PASSWORD ANV_MONITOR_PASSWORD GRAFANA_ADMIN_PASSWORD REDIS_PASSWORD IP_HASH_SECRET CANARY_TOKEN_SEED; do
  grep -q "^${k}=.\+" .env || setkv "$k" "$(rand 24)"
done
grep -q "^ORIGIN_AUTH_SECRET=.\+" .env || setkv ORIGIN_AUTH_SECRET "$(rand 32)"
grep -q "^ADMIN_TOKEN=.\+"        .env || setkv ADMIN_TOKEN "$(rand 32)"
if ! grep -q "^JWT_PRIVATE_KEY_B64=.\+" .env; then
  T=$(mktemp -d); openssl genpkey -algorithm ed25519 -out "$T/k.pem"; openssl pkey -in "$T/k.pem" -pubout -out "$T/p.pem"
  setkv JWT_PRIVATE_KEY_B64 "$(base64 -w0 "$T/k.pem")"; setkv JWT_PUBLIC_KEY_B64 "$(base64 -w0 "$T/p.pem")"; shred -u "$T"/*.pem; rmdir "$T"
fi
chmod 600 .env
echo ".env ready. Now add provider keys (Part 2) by editing .env."
EOF
chmod +x infra/scripts/gen_secrets.sh && ./infra/scripts/gen_secrets.sh
```
Hex passwords contain no quotes or special characters, so they are safe inside SQL and URLs.

## 4.3 Config files
Create `config/router.yaml`, `retrieval.yaml`, `guard.yaml`, `geo.yaml`, `tenancy.yaml`, `quotas.yaml`, `safety.yaml`, `flags.yaml` by copying the YAML documents from **SPEC §7.4** (they are the defaults). Replace placeholder model ids in `router.yaml` after Part 10 and measured limits in `quotas.yaml` after Part 10.

## 4.4 Production secrets
On the host, `.env` is mode `0600`, owned by the deploy user; keep an encrypted copy off-box: `age -r "$BACKUP_AGE_PUBLIC_KEY" .env > .env.age` (store in the password manager/Drive). Rotation: change the value, restart services; for `ORIGIN_AUTH_SECRET` update the Pages secret in the same minute (Part 16.7).

**Verify P4:** `grep -c '=.' .env` shows populated generated secrets; `git status` does not list `.env`; `stat -c %a .env` → `600`.

---

# 5. Local infrastructure with Docker Compose (S0)

## 5.1 `infra/docker/Dockerfile`
```dockerfile
# syntax=docker/dockerfile:1.7
FROM python:3.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 curl tini && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/        # pin a version tag after first build
WORKDIR /app

FROM base AS deps
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project

FROM base AS runtime
RUN useradd -r -u 10001 -m app
COPY --from=deps /app/.venv /app/.venv
COPY anveshak ./anveshak
COPY migrations ./migrations
COPY config ./config
COPY prompts ./prompts
COPY alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app
USER app
EXPOSE 8000
ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "anveshak.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]
```
(`--forwarded-allow-ips "*"` is safe only because the api is reachable solely from Caddy on the private network.)


## 5.2 `docker-compose.yml` (least-privilege: each service receives only the secrets it needs)
```yaml
name: anveshak

x-app: &app
  image: ghcr.io/${GHCR_OWNER:-local}/anveshak:${APP_TAG:-dev}      # prod: APP_TAG=prod, `docker compose pull`
  build: {context: ., dockerfile: infra/docker/Dockerfile, target: runtime}
  restart: unless-stopped
  security_opt: ["no-new-privileges:true"]
  cap_drop: ["ALL"]
  read_only: true
  tmpfs: ["/tmp", "/home/app/.cache"]
  logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}

x-env-base: &env-base
  HOME: /tmp
  ENV: ${ENV:-dev}
  LOG_LEVEL: ${LOG_LEVEL:-INFO}
  APP_NAME: ${APP_NAME:-Anveshak}
  PUBLIC_BASE_URL: ${PUBLIC_BASE_URL}
  DB_HOST: ${DB_HOST:-postgres}
  DB_PORT: ${DB_PORT:-5432}
  DB_NAME: ${DB_NAME:-anveshak}
  REDIS_STATE_HOST: ${REDIS_STATE_HOST:-redis-state}
  REDIS_CACHE_HOST: ${REDIS_CACHE_HOST:-redis-cache}
  REDIS_PASSWORD: ${REDIS_PASSWORD}
  MODEL_DIR: /models
  ML_MODE: ${ML_MODE:-inprocess}
  ML_URL: ${ML_URL:-http://ml:8100}
  ROUTER_CONFIG_PATH: ${ROUTER_CONFIG_PATH:-config/router.yaml}
  LIVE_WEB_DAILY_CAP: ${LIVE_WEB_DAILY_CAP:-40}
  TRIP_DAILY_CAP: ${TRIP_DAILY_CAP:-300}

x-env-providers: &env-providers
  GROQ_API_KEY: ${GROQ_API_KEY:-}
  GEMINI_API_KEY: ${GEMINI_API_KEY:-}
  CF_ACCOUNT_ID: ${CF_ACCOUNT_ID:-}
  CF_AI_TOKEN: ${CF_AI_TOKEN:-}
  OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-}
  LLAMA_URL: ${LLAMA_URL:-}
  TAVILY_API_KEY: ${TAVILY_API_KEY:-}
  EXA_API_KEY: ${EXA_API_KEY:-}
  YOUTUBE_API_KEY: ${YOUTUBE_API_KEY:-}
  PODCAST_INDEX_KEY: ${PODCAST_INDEX_KEY:-}
  PODCAST_INDEX_SECRET: ${PODCAST_INDEX_SECRET:-}
  ORS_API_KEY: ${ORS_API_KEY:-}
  ORS_BASE_URL: ${ORS_BASE_URL:-https://api.openrouteservice.org}
  GEO_DEFAULT_COUNTRY: ${GEO_DEFAULT_COUNTRY:-IN}
  NOMINATIM_USER_AGENT: ${NOMINATIM_USER_AGENT}
  FETCH_USER_AGENT: ${FETCH_USER_AGENT}

x-env-session: &env-session
  JWT_PRIVATE_KEY_B64: ${JWT_PRIVATE_KEY_B64}
  JWT_PUBLIC_KEY_B64: ${JWT_PUBLIC_KEY_B64}
  JWT_KID: ${JWT_KID:-k1}
  IP_HASH_SECRET: ${IP_HASH_SECRET}
  CANARY_TOKEN_SEED: ${CANARY_TOKEN_SEED}
  TURNSTILE_SITE_KEY: ${TURNSTILE_SITE_KEY}
  TURNSTILE_SECRET: ${TURNSTILE_SECRET}
  ORIGIN_AUTH_SECRET: ${ORIGIN_AUTH_SECRET}
  ENFORCE_ORIGIN_AUTH: ${ENFORCE_ORIGIN_AUTH:-false}

services:
  postgres:
    image: pgvector/pgvector:pg16                       # pin by digest after first pull
    restart: unless-stopped
    environment:                                         # only the database container sees all DB role passwords
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: ${PG_SUPERUSER_PASSWORD}
      POSTGRES_DB: ${DB_NAME:-anveshak}
      ANV_OWNER_PASSWORD: ${ANV_OWNER_PASSWORD}
      ANV_APP_PASSWORD: ${ANV_APP_PASSWORD}
      ANV_PUB_RO_PASSWORD: ${ANV_PUB_RO_PASSWORD}
      ANV_MAINT_PASSWORD: ${ANV_MAINT_PASSWORD}
      ANV_MONITOR_PASSWORD: ${ANV_MONITOR_PASSWORD}
    command: >
      postgres -c shared_buffers=512MB -c effective_cache_size=1536MB -c work_mem=8MB
      -c maintenance_work_mem=128MB -c max_connections=80 -c random_page_cost=1.1
      -c shared_preload_libraries=pg_stat_statements
    volumes: ["pgdata:/var/lib/postgresql/data", "./infra/postgres/init:/docker-entrypoint-initdb.d:ro"]
    healthcheck: {test: ["CMD-SHELL", "pg_isready -U postgres -d ${DB_NAME:-anveshak}"], interval: 10s, timeout: 5s, retries: 12}
    shm_size: 256mb
    mem_limit: 2g

  redis-state:                                           # limits, bans, denylist, job queue: NEVER evicted
    image: redis:7-alpine
    restart: unless-stopped
    command: ["redis-server", "--requirepass", "${REDIS_PASSWORD}", "--appendonly", "yes", "--appendfsync", "everysec",
              "--maxmemory", "128mb", "--maxmemory-policy", "noeviction"]
    environment: {REDISCLI_AUTH: "${REDIS_PASSWORD}"}
    volumes: ["redisstate:/data"]
    healthcheck: {test: ["CMD-SHELL", "redis-cli ping | grep PONG"], interval: 10s, timeout: 3s, retries: 10}
    mem_limit: 200m

  redis-cache:                                           # response/page/geo caches only: LRU eviction is fine
    image: redis:7-alpine
    restart: unless-stopped
    command: ["redis-server", "--requirepass", "${REDIS_PASSWORD}", "--save", "", "--appendonly", "no",
              "--maxmemory", "192mb", "--maxmemory-policy", "allkeys-lru"]
    environment: {REDISCLI_AUTH: "${REDIS_PASSWORD}"}
    healthcheck: {test: ["CMD-SHELL", "redis-cli ping | grep PONG"], interval: 10s, timeout: 3s, retries: 10}
    mem_limit: 260m

  api:
    <<: *app
    command: ["uvicorn", "anveshak.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]
    environment: {<<: [*env-base, *env-providers, *env-session], ANV_APP_PASSWORD: "${ANV_APP_PASSWORD}"}
    volumes: ["./models:/models:ro", "./config:/app/config:ro"]
    depends_on: {postgres: {condition: service_healthy}, redis-state: {condition: service_healthy}, redis-cache: {condition: service_healthy}}
    healthcheck: {test: ["CMD", "curl", "-fsS", "http://localhost:8000/healthz"], interval: 15s, timeout: 3s, retries: 5, start_period: 40s}
    mem_limit: 2500m

  admin:                                                 # separate listener; never proxied by Caddy
    <<: *app
    command: ["uvicorn", "anveshak.api.admin:app", "--host", "0.0.0.0", "--port", "8081"]
    environment: {<<: [*env-base, *env-providers], ADMIN_TOKEN: "${ADMIN_TOKEN}", ANV_APP_PASSWORD: "${ANV_APP_PASSWORD}",
                  ANV_PUB_RO_PASSWORD: "${ANV_PUB_RO_PASSWORD}", ANV_MAINT_PASSWORD: "${ANV_MAINT_PASSWORD}"}
    ports: ["127.0.0.1:8081:8081"]
    depends_on: {postgres: {condition: service_healthy}, redis-state: {condition: service_healthy}}
    mem_limit: 400m

  worker:
    <<: *app
    command: ["arq", "anveshak.workers.main.WorkerSettings"]
    environment: {<<: [*env-base, *env-providers], ANV_APP_PASSWORD: "${ANV_APP_PASSWORD}", ANV_MAINT_PASSWORD: "${ANV_MAINT_PASSWORD}",
                  CANARY_TOKEN_SEED: "${CANARY_TOKEN_SEED}"}
    volumes: ["./models:/models:ro", "./config:/app/config:ro"]
    depends_on: {postgres: {condition: service_healthy}, redis-state: {condition: service_healthy}}
    mem_limit: 1200m

  migrate:                                               # one-off: `make migrate`
    <<: *app
    profiles: ["ops"]
    restart: "no"
    command: ["alembic", "upgrade", "head"]
    environment: {DB_HOST: "${DB_HOST:-postgres}", DB_PORT: "${DB_PORT:-5432}", DB_NAME: "${DB_NAME:-anveshak}", ANV_OWNER_PASSWORD: "${ANV_OWNER_PASSWORD}", HOME: /tmp}
    depends_on: {postgres: {condition: service_healthy}}

  caddy:
    image: caddy:2-alpine
    restart: unless-stopped
    environment: {ORIGIN_AUTH_SECRET: "${ORIGIN_AUTH_SECRET}"}
    volumes: ["./infra/caddy/Caddyfile:/etc/caddy/Caddyfile:ro"]
    ports: ["127.0.0.1:8080:8080"]                      # loopback only; Tailscale Funnel connects here
    depends_on: [api]
    mem_limit: 128m

  # ---------- optional profiles ----------
  ml:                                                    # L1: one shared model service instead of one copy per replica
    <<: *app
    profiles: ["ml"]
    command: ["uvicorn", "anveshak.core.ml.service:app", "--host", "0.0.0.0", "--port", "8100", "--workers", "1"]
    environment: {<<: *env-base}
    volumes: ["./models:/models:ro"]
    mem_limit: 1700m

  prometheus:
    profiles: ["obs"]
    image: prom/prometheus:latest                       # pin
    restart: unless-stopped
    command: ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.retention.time=15d"]
    volumes: ["./infra/prometheus:/etc/prometheus:ro", "promdata:/prometheus"]
    ports: ["127.0.0.1:9090:9090"]
    mem_limit: 400m
  alertmanager:
    profiles: ["obs"]
    image: prom/alertmanager:latest
    volumes: ["./infra/alertmanager:/etc/alertmanager:ro"]
    mem_limit: 80m
  grafana:
    profiles: ["obs"]
    image: grafana/grafana-oss:latest                   # pin
    restart: unless-stopped
    environment: {GF_SECURITY_ADMIN_PASSWORD: "${GRAFANA_ADMIN_PASSWORD}", GF_USERS_ALLOW_SIGN_UP: "false", ANV_PUB_RO_PASSWORD: "${ANV_PUB_RO_PASSWORD}"}
    volumes: ["grafdata:/var/lib/grafana", "./infra/grafana/provisioning:/etc/grafana/provisioning:ro"]
    ports: ["127.0.0.1:3000:3000"]
    mem_limit: 300m
  postgres-exporter:
    profiles: ["obs"]
    image: quay.io/prometheuscommunity/postgres-exporter:latest
    environment: {DATA_SOURCE_NAME: "postgresql://anv_monitor:${ANV_MONITOR_PASSWORD}@postgres:5432/${DB_NAME:-anveshak}?sslmode=disable"}
    mem_limit: 100m
  redis-exporter:
    profiles: ["obs"]
    image: oliver006/redis_exporter:latest
    environment: {REDIS_ADDR: "redis://redis-state:6379", REDIS_PASSWORD: "${REDIS_PASSWORD}"}
    mem_limit: 60m
  node-exporter:
    profiles: ["obs"]
    image: prom/node-exporter:latest
    volumes: ["/:/host:ro,rslave"]
    command: ["--path.rootfs=/host"]
    mem_limit: 60m

  llama:                                                 # optional local degrade tier (T3)
    profiles: ["localllm"]
    image: ghcr.io/ggml-org/llama.cpp:server
    command: ["-m", "/models/llm/model.gguf", "-c", "4096", "--parallel", "2", "--host", "0.0.0.0", "--port", "8082"]
    volumes: ["./models:/models:ro"]
    mem_limit: 2500m

  attack-site:                                           # D5 fixture pages
    profiles: ["eval"]
    image: nginx:alpine
    volumes: ["./evals/attacks/site:/usr/share/nginx/html:ro"]
    ports: ["127.0.0.1:9099:80"]

networks:
  default:
    ipam: {config: [{subnet: 172.31.0.0/24}]}           # fixed subnet so the host firewall rules (Part 16.2) can target it
volumes: {pgdata: {}, redisstate: {}, promdata: {}, grafdata: {}}
```
Scale at L1 (no published port on `api`, so replicas are safe): `docker compose --profile ml up -d && docker compose up -d --scale api=3 --scale worker=2` with `ML_MODE=remote`.
## 5.3 `infra/caddy/Caddyfile`
```
{
	admin off
	auto_https off
	servers {
		timeouts {
			read_header 10s
			read_body   30s
			write       0s        # SSE streams stay open
			idle        2m
		}
	}
}

:8080 {
	@noauth not header X-Origin-Auth {$ORIGIN_AUTH_SECRET}
	respond @noauth 403

	header -Server
	request_body { max_size 12MB }

	@apipaths path /v1/* /healthz /readyz /mcp /mcp/*
	handle @apipaths {
		reverse_proxy {
			dynamic a { name api port 8000 refresh 5s }
			lb_policy least_conn
			flush_interval -1
			transport http { response_header_timeout 120s }
		}
	}
	handle { respond 404 }
}
```
`/metrics` and the admin app are intentionally not routed. Validate: `docker run --rm -v "$PWD/infra/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" -e ORIGIN_AUTH_SECRET=x caddy:2-alpine caddy validate --config /etc/caddy/Caddyfile`.

## 5.4 Prometheus
`infra/prometheus/prometheus.yml`:
```yaml
global: {scrape_interval: 15s, evaluation_interval: 15s}
rule_files: ["/etc/prometheus/alerts.yml"]
scrape_configs:
  - job_name: api
    dns_sd_configs: [{names: ["api"], type: A, port: 8000}]
    metrics_path: /metrics
  - job_name: worker
    static_configs: [{targets: ["worker:9101"]}]
  - job_name: postgres
    static_configs: [{targets: ["postgres-exporter:9187"]}]
  - job_name: redis
    static_configs: [{targets: ["redis-exporter:9121"]}]
  - job_name: node
    static_configs: [{targets: ["node-exporter:9100"]}]
```
`infra/prometheus/alerts.yml`:
```yaml
groups:
- name: anveshak-slo
  rules:
  - alert: FirstCardSlow
    expr: histogram_quantile(0.95, sum by (le) (rate(anv_first_card_seconds_bucket[15m]))) > 5
    for: 15m
    labels: {severity: page}
    annotations: {summary: "p95 first card > 5 s"}
  - alert: ErrorBudgetFastBurn
    expr: sum(rate(anv_request_duration_seconds_count{route="/v1/search",status=~"5.."}[1h])) / sum(rate(anv_request_duration_seconds_count{route="/v1/search"}[1h])) > 0.02
    for: 10m
    labels: {severity: page}
  - alert: QuoteVerifyFailHigh
    expr: sum(rate(anv_quote_verify_fail_total[30m])) / clamp_min(sum(rate(anv_summary_bullets_total[30m])), 1) > 0.10
    for: 30m
    labels: {severity: ticket}
  - alert: InjectionFlagSpike
    expr: sum(rate(anv_injection_flags_total[10m])) > 3 * sum(rate(anv_injection_flags_total[1d]))
    for: 15m
    labels: {severity: ticket}
  - alert: QuotaLow
    expr: min(anv_provider_quota_remaining_ratio) < 0.2
    for: 5m
    labels: {severity: ticket}
  - alert: QuotaExhaustionForecast
    expr: anv_forecast_exhaust_probability > 0.5
    for: 30m
    labels: {severity: ticket}
  - alert: QueueLag
    expr: max(anv_queue_lag_seconds) > 300
    for: 10m
    labels: {severity: ticket}
  - alert: HostMemoryHigh
    expr: (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) > 0.9
    for: 10m
    labels: {severity: page}
  - alert: ModelDrift
    expr: max(anv_model_drift_psi) > 0.2
    for: 1h
    labels: {severity: ticket}
```
## 5.5 Grafana provisioning
`infra/grafana/provisioning/datasources/ds.yml`:
```yaml
apiVersion: 1
datasources:
  - {name: Prometheus, type: prometheus, access: proxy, url: http://prometheus:9090, isDefault: true}
  - name: Postgres
    type: postgres
    url: postgres:5432
    user: anv_pub_ro
    secureJsonData: {password: "${ANV_PUB_RO_PASSWORD}"}
    jsonData: {database: anveshak, sslmode: disable, postgresVersion: 1600}
```
(Pass `ANV_PUB_RO_PASSWORD` into the grafana service environment if you use the Postgres datasource.) Dashboards are built in Part 12.

## 5.6 Start and verify
```bash
make up                         # builds image; starts postgres, redis-state, redis-cache, api, admin, worker, caddy
docker compose ps               # all healthy (api may take ~40 s)
docker compose --profile obs up -d   # optional Prometheus + Grafana + exporters
```
**Verify P5:** `docker compose ps` shows healthy services; `curl -s -o /dev/null -w "%{http_code}\n" localhost:8080/healthz` → `403` (no origin secret); with it → `200`:
`curl -s -H "X-Origin-Auth: $(grep ^ORIGIN_AUTH_SECRET .env | cut -d= -f2)" localhost:8080/healthz`.
(The api image needs the app code from S0; until then, run only `postgres` and `redis`: `docker compose up -d postgres redis-state redis-cache`.)


---

# 6. Database (S0)

## 6.1 Roles, extensions, role settings — `infra/postgres/init/00-init.sh`
```bash
cat > infra/postgres/init/00-init.sh <<'EOF2'
#!/bin/bash
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  CREATE EXTENSION IF NOT EXISTS vector;
  CREATE EXTENSION IF NOT EXISTS pgcrypto;
  CREATE EXTENSION IF NOT EXISTS pg_trgm;
  CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

  CREATE ROLE anv_owner   LOGIN PASSWORD '${ANV_OWNER_PASSWORD}';
  CREATE ROLE anv_app     LOGIN PASSWORD '${ANV_APP_PASSWORD}';
  CREATE ROLE anv_pub_ro  LOGIN PASSWORD '${ANV_PUB_RO_PASSWORD}';
  CREATE ROLE anv_maint   LOGIN BYPASSRLS PASSWORD '${ANV_MAINT_PASSWORD}';
  CREATE ROLE anv_monitor LOGIN PASSWORD '${ANV_MONITOR_PASSWORD}';
  GRANT pg_monitor TO anv_monitor;

  ALTER DATABASE ${POSTGRES_DB} OWNER TO anv_owner;
  REVOKE ALL ON DATABASE ${POSTGRES_DB} FROM PUBLIC;
  GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO anv_owner, anv_app, anv_pub_ro, anv_maint, anv_monitor;
  ALTER SCHEMA public OWNER TO anv_owner;
  REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  GRANT USAGE ON SCHEMA public TO anv_app, anv_maint;

  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO anv_app, anv_maint;
  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO anv_app, anv_maint;

  ALTER ROLE anv_pub_ro SET default_transaction_read_only = on;
  ALTER ROLE anv_pub_ro SET statement_timeout = '2s';
  ALTER ROLE anv_pub_ro SET idle_in_transaction_session_timeout = '3s';
  ALTER ROLE anv_pub_ro SET search_path = pub;
  ALTER ROLE anv_app    SET statement_timeout = '15s';
  ALTER ROLE anv_app    SET idle_in_transaction_session_timeout = '30s';
EOSQL
EOF2
chmod +x infra/postgres/init/00-init.sh
```
Runs only on a **fresh data volume**; to redo in development: `docker compose down -v && make up`.

## 6.2 Alembic
```bash
uv run alembic init -t async migrations
```
Edit `alembic.ini`: set `script_location = migrations`. Edit `migrations/env.py` so the URL comes from the environment (owner role):
```python
# migrations/env.py (key lines)
import os
from sqlalchemy.ext.asyncio import create_async_engine
def _url() -> str:
    if os.getenv("DATABASE_URL_OWNER"):
        return os.environ["DATABASE_URL_OWNER"]
    return (f"postgresql+asyncpg://anv_owner:{os.environ['ANV_OWNER_PASSWORD']}"
            f"@{os.getenv('DB_HOST','postgres')}:{os.getenv('DB_PORT','5432')}/{os.getenv('DB_NAME','anveshak')}")
# in run_migrations_online(): connectable = create_async_engine(_url())
```
**Baseline migration from SPEC §6** — extract the SQL block and strip extension/role statements:
```bash
cat > infra/scripts/extract_ddl.py <<'EOF'
import re, sys
spec = open("docs/SPEC.md", encoding="utf-8").read()
start = spec.index("## 6. Data model")
block = re.search(r"```sql\n(.*?)```", spec[start:], re.S).group(1)
out = [l for l in block.splitlines() if not re.match(r"\s*CREATE EXTENSION", l)]
sys.stdout.write("\n".join(out) + "\n")
EOF
python infra/scripts/extract_ddl.py > migrations/sql/0001_baseline.sql
uv run alembic revision -m "baseline" --rev-id 0001
```
In `migrations/versions/0001_baseline.py`:
```python
from pathlib import Path
from alembic import op
def upgrade():
    sql = (Path(__file__).resolve().parents[1] / "sql" / "0001_baseline.sql").read_text()
    op.execute(sql)
def downgrade():
    raise NotImplementedError("forward-only baseline")
```
Second migration for the public share function:
```bash
uv run alembic revision -m "share function" --rev-id 0002
```
```python
def upgrade():
    op.execute("ALTER TABLE share_links NO FORCE ROW LEVEL SECURITY")
    op.execute("""
    CREATE OR REPLACE FUNCTION get_share(p_id text) RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
      SELECT snapshot FROM share_links WHERE id = p_id AND NOT revoked AND expires_at > now();
    $$""")
    op.execute("REVOKE ALL ON FUNCTION get_share(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION get_share(text) TO anv_app")
```
Apply: `make migrate`. (Migration rules: expand → backfill → contract; never edit an applied migration.)

## 6.3 Seeds
`make seed` runs `anveshak.core.common.seed` (as the `admin` service, role `anv_maint`): upserts `plans` and `flags` from `config/tenancy.yaml` and `config/flags.yaml`; idempotent.

## 6.4 RLS and role tests (`tests/test_db_security.py`) — must pass before moving on
1. Two principals with one `runs` row each (inserted as `anv_maint`).
2. As `anv_app` with `SET LOCAL app.principal = A`: `count(*) FROM runs` = 1 (A's); with B = 1 (B's); unset = 0.
3. As `anv_app`: inserting a row for B while principal = A fails (`WITH CHECK`).
4. As `anv_pub_ro`: can select `pub.*`; cannot select base tables; `INSERT/UPDATE/DELETE` fail; `SELECT pg_sleep(3)` cancelled by `statement_timeout`.
5. `get_share('x')` returns null for unknown ids; the snapshot for a valid id.
6. Deleting a `principals` row cascades to every owned table.
7. The `api` container's environment contains **no** superuser, owner or maint password (`docker compose exec api env | grep -E 'SUPERUSER|OWNER|MAINT'` → empty).

## 6.5 Backup primitive
`docker compose exec -T postgres pg_dump -U postgres -d anveshak -Fc > /tmp/test.dump && pg_restore --list /tmp/test.dump | head` (dump as superuser; non-superusers fail on forced-RLS tables).

**Verify P6:** `uv run alembic current` is at head; `make seed` prints plan/flag counts; `make test` runs `test_db_security.py` green.


---

# 7. Model assets (S2)

## 7.1 Export and quantize (`infra/scripts/export_models.sh`)
```bash
cat > infra/scripts/export_models.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
uv sync --group export
ARCH=$(uname -m); Q="--avx2"; [ "$ARCH" = "aarch64" ] && Q="--arm64"
mkdir -p models/embed models/rerank models/scan models/llm
export_one () {  # name hf_id task outdir
  uv run optimum-cli export onnx --model "$2" --task "$3" "models/$4/$1-onnx"
  uv run optimum-cli onnxruntime quantize $Q --onnx_model "models/$4/$1-onnx" -o "models/$4/$1-int8"
  cp models/$4/$1-onnx/{tokenizer.json,tokenizer_config.json,config.json} "models/$4/$1-int8/" 2>/dev/null || true
}
export_one e5-small       intfloat/multilingual-e5-small                 feature-extraction  embed
export_one minilm-l12     cross-encoder/ms-marco-MiniLM-L-12-v2          text-classification rerank
export_one deberta-pi     protectai/deberta-v3-base-prompt-injection-v2  text-classification scan
uv run python infra/scripts/model_manifest.py
EOF
chmod +x infra/scripts/export_models.sh && make models
```
Notes: `multilingual-e5-small` expects the prefixes `"query: "` (queries) and `"passage: "` (card text) — implement in the embedder wrapper; pooling = mean over tokens with attention mask, then L2-normalize. If a model export fails, check its licence/availability on Hugging Face (log in first: `uv run huggingface-cli login` or set `HF_TOKEN`). Candidate embedders/rerankers for the bake-off are listed in BLUEPRINT §5.6/§5.8; re-run the script with different ids and compare in Part 13.

## 7.2 Manifest with checksums — `infra/scripts/model_manifest.py`
```python
import hashlib, json, pathlib
root = pathlib.Path("models"); out = {}
for p in sorted(root.rglob("*.onnx")):
    h = hashlib.sha256(p.read_bytes()).hexdigest()
    out[str(p.relative_to(root))] = h
(root / "manifest.json").write_text(json.dumps(out, indent=2))
print(f"{len(out)} model files hashed")
```
Register them as `candidate` rows via the admin CLI later (`anv-admin models register models/manifest.json`); the loader refuses unregistered/modified files in `prod`.

## 7.3 Latency benchmark — `infra/scripts/bench_models.py`
Write a script that loads each ONNX model with `onnxruntime` (`intra_op_num_threads = 2`), runs 200 queries (batch 1) and a 50-pair re-rank batch, and prints **p50/p95 ms** and RSS. Record results in `docs/model-bench.md` (these are your NFR-P6 numbers and EXP-03/EXP-08 inputs).

## 7.4 Optional local degrade model
Download a small instruct GGUF (≈ 1.5B, Q4) to `models/llm/model.gguf`, start `docker compose --profile localllm up -d llama`, set `LLAMA_URL=http://llama:8082` and enable tier T3 in `router.yaml`. Used only when providers are down.

**Verify P7:** `models/*/*-int8` exist; `models/manifest.json` has hashes; `docs/model-bench.md` has p50/p95 numbers.

---

# 8. Run the backend and smoke-test (S0–S2)

## 8.1 Module build order (write the test first; "done when" is the acceptance)
| # | Module | Done when |
|---|---|---|
| 1 | `common/config.py` (settings, URLs from parts), logging, request ids | `/healthz` 200 |
| 2 | `common/db.py`: async engine (role `anv_app`), `principal_tx(pid)` doing `SET LOCAL app.principal` | RLS tests pass |
| 3 | `tenancy/session.py`: JWT issue/verify (EdDSA), cookie/header extraction, denylist in redis-state, `POST /v1/sessions` | FR-S1–S4 |
| 4 | `tenancy/limits.py`: Lua token bucket, concurrency counter, plan lookup, headers, global pools | FR-U1/U2 |
| 5 | `gateway/` with one provider, token accountant, ledger, cache, single-flight | B0 runs through the gateway |
| 6 | `retrieval/adapters/` (Tavily, Exa, YouTube/podcast RSS) + `cards/` | B0 baseline (Part 13) |
| 7 | `guard/fetch.py` (SSRF-safe), `sanitize.py`, `verify.py`, `safety.py` | SSRF + quote + safety tests |
| 8 | FTS + vector retrieval + RRF | recall tests |
| 9 | ONNX embedder/re-ranker + calibrator | NFR-P2 numbers recorded |
| 10 | Discover pipeline + SSE `/v1/search` + minimal UI | FR-D1–D12 |
| 11 | injection scanner + output filter | D5 smoke |
| 12 | trust endpoint + metrics | FR-X2 |
| 13 | clarify gate, Decide, Simplify, star/share | FR-D3, FR-T1, FR-M1, FR-L* |
| 14 | `geo/` adapters + trip pipeline | FR-T2–T9 |
| 15 | abuse rules, keys, admin app + CLI, flags | FR-S6, FR-U3–U6 |
| 16 | Refine agent + MCP server; admin SQL tool | FR-R1, FR-X1, FR-Q1 |
| 17 | `ml/`: calibrator, scanner benchmark, forecaster, registry, drift, weekly report | FR-ML* |

## 8.2 Dev override (ports on loopback; remove before scaling or production)
```bash
cat > docker-compose.override.yml <<'EOF2'
services:
  postgres:    {ports: ["127.0.0.1:5432:5432"]}
  redis-state: {ports: ["127.0.0.1:6379:6379"]}
  api:         {ports: ["127.0.0.1:8000:8000"]}
EOF2
```

## 8.3 Start and smoke-test
```bash
make up && make migrate && make seed
O="X-Origin-Auth: $(grep ^ORIGIN_AUTH_SECRET .env | cut -d= -f2)"
curl -s localhost:8000/healthz                                                # {"status":"ok"}
TOKEN=$(curl -s -X POST localhost:8000/v1/sessions | jq -r .token)
curl -s localhost:8000/v1/search -H 'Content-Type: application/json' -d '{"text":"beginner video on how database indexes work","stream":false}' | jq '{state, n:(.results|length)}'
curl -s localhost:8000/v1/search -H "X-Session-Token: $TOKEN" -H 'Content-Type: application/json' -d '{"text":"podcast on pricing mistakes by founders","stream":false}' | jq .state
curl -s localhost:8000/v1/history -H "X-Session-Token: $TOKEN" | jq '.items|length'          # 1
curl -N localhost:8000/v1/search -H 'Content-Type: application/json' -H 'Accept: text/event-stream' -d '{"text":"explain database indexes simply"}' | head -20
curl -s localhost:8000/v1/trip -H 'Content-Type: application/json' -d '{"origin":{"text":"Andheri"},"destination":{"text":"Navi Mumbai"},"stream":false}' | jq '{modes:[.modes[]|{mode,minutes,basis}], degraded}'
# keyless limits are 1/min and 3/day: the 2nd request inside a minute must be refused
for i in 1 2 3 4; do curl -s -o /dev/null -w "%{http_code} " localhost:8000/v1/search -H 'Content-Type: application/json' -d '{"text":"test '$i'","stream":false}'; done; echo   # 200 429 429 429
curl -s localhost:8000/v1/sessions/export -H "X-Session-Token: $TOKEN" | jq 'keys'
curl -s -X DELETE localhost:8000/v1/sessions/me -H "X-Session-Token: $TOKEN" -o /dev/null -w "%{http_code}\n"   # 204
curl -s localhost:8000/v1/history -H "X-Session-Token: $TOKEN" -o /dev/null -w "%{http_code}\n"              # 401
curl -s localhost:8080/healthz -o /dev/null -w "%{http_code}\n"                                              # 403 through Caddy without the secret
curl -s localhost:8080/healthz -H "$O" -o /dev/null -w "%{http_code}\n"                                      # 200
curl -s localhost:8081/admin/flags -H "X-Admin-Token: $(grep ^ADMIN_TOKEN .env | cut -d= -f2)" | jq .       # admin listener
npx @modelcontextprotocol/inspector     # connect to http://localhost:8080/mcp with header X-Origin-Auth
```
**Verify P8:** every line behaves as commented; `make test` green. (Numbers differ; shapes and status codes must match.)

---

# 9. Frontend and edge (S2, S5–S8)

## 9.1 Vite + PWA config — `web/vite.config.ts`
```ts
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      registerType: "autoUpdate",
      manifest: {
        name: "Anveshak", short_name: "Anveshak", description: "Describe it. Get the best sources — or an honest not-found.",
        start_url: "/", display: "standalone", background_color: "#ffffff", theme_color: "#1d4ed8",
        icons: [
          { src: "/icons/192.png", sizes: "192x192", type: "image/png" },
          { src: "/icons/512.png", sizes: "512x512", type: "image/png" },
          { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
        ],
      },
      workbox: {
        navigateFallback: "/index.html",
        navigateFallbackDenylist: [/^\/v1\//, /^\/mcp/, /^\/healthz/, /^\/s\//],
        runtimeCaching: [{ urlPattern: /^\/v1\//, handler: "NetworkOnly" }],
      },
    }),
  ],
  server: { proxy: { "/v1": "http://127.0.0.1:8000", "/mcp": "http://127.0.0.1:8000" } },
});
```
Create icons (192, 512, maskable) in `web/public/icons/`.

## 9.2 Security headers — `web/public/_headers`
```
/*
  Content-Security-Policy: default-src 'self'; script-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; connect-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Permissions-Policy: geolocation=(self), microphone=(), camera=()
  Strict-Transport-Security: max-age=31536000; includeSubDomains
```
(If Vite inlines styles, add a hash/nonce or configure `build.cssCodeSplit`; test in the browser console for CSP violations.)

## 9.3 Pages Functions proxy
`web/functions/_lib/proxy.ts`:
```ts
export interface Env { ORIGIN_URL: string; ORIGIN_AUTH_SECRET: string }

export async function proxy(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const target = new URL(url.pathname + url.search, env.ORIGIN_URL);
  const headers = new Headers(request.headers);
  headers.delete("host");
  headers.set("X-Origin-Auth", env.ORIGIN_AUTH_SECRET);
  headers.set("X-Client-IP", request.headers.get("CF-Connecting-IP") ?? "");
  headers.set("X-Forwarded-Host", url.host);
  const hasBody = !["GET", "HEAD"].includes(request.method);
  const upstream = await fetch(target.toString(), {
    method: request.method, headers, body: hasBody ? request.body : undefined, redirect: "manual",
  });
  const out = new Headers(upstream.headers);
  out.set("Cache-Control", "no-store");
  out.delete("server");
  return new Response(upstream.body, { status: upstream.status, statusText: upstream.statusText, headers: out });
}
```
`web/functions/v1/[[path]].ts`, `web/functions/mcp/[[path]].ts`, `web/functions/healthz.ts` (each):
```ts
import { proxy, Env } from "../_lib/proxy";   // adjust relative path for mcp/ and healthz.ts
export const onRequest: PagesFunction<Env> = ({ request, env }) => proxy(request, env);
```
`web/functions/s/[id].ts` (share page with Open Graph tags):
```ts
import { Env } from "../_lib/proxy";
const esc = (s: string) => s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!));
export const onRequestGet: PagesFunction<Env> = async ({ params, env, request }) => {
  const id = String(params.id);
  const r = await fetch(new URL(`/v1/share/${encodeURIComponent(id)}`, env.ORIGIN_URL).toString(),
    { headers: { "X-Origin-Auth": env.ORIGIN_AUTH_SECRET } });
  const snap: any = r.ok ? await r.json() : null;
  const title = esc(snap?.title ?? "Anveshak result");
  const desc = esc(snap?.summary ?? "Describe what you want. Get the best sources, with proof.");
  const dest = `/?share=${encodeURIComponent(id)}`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title>
  <meta property="og:title" content="${title}"><meta property="og:description" content="${desc}"><meta property="og:type" content="website">
  <meta name="twitter:card" content="summary"><meta http-equiv="refresh" content="0;url=${dest}"></head>
  <body><a href="${dest}">Open</a></body></html>`;
  return new Response(html, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "public, max-age=300" } });
};
```
Local dev vars — `web/.dev.vars` (git-ignored):
```
ORIGIN_URL=http://127.0.0.1:8080
ORIGIN_AUTH_SECRET=<same value as in .env>
```
Run: `cd web && npm run build && npx wrangler pages dev dist --port 8788` then open `http://localhost:8788` and confirm `/v1/usage` and `/healthz` work through the proxy.

## 9.4 Client helpers
`web/src/lib/sse.ts` — POST-based SSE (EventSource cannot POST):
```ts
export async function* streamEvents(url: string, body: unknown, signal?: AbortSignal) {
  const res = await fetch(url, {
    method: "POST", signal, credentials: "same-origin",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream", "X-Anv-Client": "web" },
    body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += value;
    let i: number;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, i); buf = buf.slice(i + 2);
      let event = "message", data = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) yield { event, data: JSON.parse(data) };
    }
  }
}
```
`web/src/lib/location.ts` — permission state machine (called **only** from a button handler):
```ts
export type Loc =
  | { ok: true; lat: number; lon: number }
  | { ok: false; reason: "denied" | "timeout" | "unavailable" | "unsupported" };

function once(): Promise<Loc> {
  return new Promise(resolve => {
    if (!("geolocation" in navigator)) return resolve({ ok: false, reason: "unsupported" });
    navigator.geolocation.getCurrentPosition(
      p => resolve({ ok: true, lat: p.coords.latitude, lon: p.coords.longitude }),
      e => resolve({ ok: false, reason: e.code === 1 ? "denied" : e.code === 3 ? "timeout" : "unavailable" }),
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 60000 },
    );
  });
}
export async function useMyLocation(): Promise<Loc> {
  const first = await once();
  if (first.ok || first.reason === "denied" || first.reason === "unsupported") return first;
  return once();               // one automatic retry for timeout/unavailable
}
```
UI contract: show "Used once to set your start point. Not stored." above the button; on `ok:false` focus the **From** input and show the inline fallback message; send `{lat,lon}` only inside the POST body; never put them in the URL, `localStorage` or analytics.
Other client features (checklist): deep-link parser for `?q=&from=&to=`; Web Share API with `https://wa.me/?text=` fallback; templates from `web/src/templates.json` (≥ 10 entries); `i18next` catalogs `en.json`/`hi.json`; Turnstile widget loaded from `https://challenges.cloudflare.com/turnstile/v0/api.js` and shown only when the API returns `challenge_required`.

## 9.5 Verify P9
`npm run build` succeeds; Lighthouse (Chrome DevTools) on `wrangler pages dev` shows PWA installable, LCP target in SPEC §3.4; geolocation prompt appears **only** after tapping the button; denying it keeps the form usable.

---

# 10. Providers, quotas and geo (S1, S8)

## 10.1 Provider smoke tests — `infra/scripts/provider_smoke.sh`
```bash
cat > infra/scripts/provider_smoke.sh <<'EOF'
#!/usr/bin/env bash
set -uo pipefail; cd "$(dirname "$0")/../.."; set -a; source .env; set +a
ok(){ echo "OK   $1"; }; bad(){ echo "FAIL $1"; }
curl -fsS https://api.groq.com/openai/v1/models -H "Authorization: Bearer $GROQ_API_KEY" >/dev/null && ok groq || bad groq
curl -fsS "https://generativelanguage.googleapis.com/v1beta/models?key=$GEMINI_API_KEY" >/dev/null && ok gemini || bad gemini
curl -fsS "https://api.cloudflare.com/client/v4/accounts/$CF_ACCOUNT_ID/ai/models/search" -H "Authorization: Bearer $CF_AI_TOKEN" >/dev/null && ok cf-ai || bad cf-ai
[ -n "${OPENROUTER_API_KEY:-}" ] && { curl -fsS https://openrouter.ai/api/v1/models >/dev/null && ok openrouter || bad openrouter; }
curl -fsS https://api.tavily.com/search -H "Authorization: Bearer $TAVILY_API_KEY" -H 'Content-Type: application/json' -d '{"query":"database indexes explained","max_results":2}' >/dev/null && ok tavily || bad tavily
curl -fsS https://api.exa.ai/search -H "x-api-key: $EXA_API_KEY" -H 'Content-Type: application/json' -d '{"query":"a beginner-friendly blog explaining database indexes","numResults":2}' >/dev/null && ok exa || bad exa
curl -fsS "https://www.googleapis.com/youtube/v3/search?part=snippet&q=database+indexes&maxResults=2&type=video&key=$YOUTUBE_API_KEY" >/dev/null && ok youtube || bad youtube
D=$(date +%s); H=$(printf "%s%s%s" "$PODCAST_INDEX_KEY" "$PODCAST_INDEX_SECRET" "$D" | sha1sum | cut -d' ' -f1)
curl -fsS "https://api.podcastindex.org/api/1.0/search/byterm?q=databases" -H "User-Agent: Anveshak/1.0" -H "X-Auth-Date: $D" -H "X-Auth-Key: $PODCAST_INDEX_KEY" -H "Authorization: $H" >/dev/null && ok podcastindex || bad podcastindex
curl -fsS "${ORS_BASE_URL}/geocode/search?api_key=$ORS_API_KEY&text=Andheri%20Mumbai&boundary.country=IN&size=3" >/dev/null && ok ors-geocode || bad ors-geocode
curl -fsS -X POST "${ORS_BASE_URL}/v2/directions/driving-car" -H "Authorization: $ORS_API_KEY" -H 'Content-Type: application/json' -d '{"coordinates":[[72.8465,19.1197],[73.0297,19.0330]]}' >/dev/null && ok ors-directions || bad ors-directions
curl -fsS "https://nominatim.openstreetmap.org/search?q=Andheri+Mumbai&format=json&limit=1" -H "User-Agent: $NOMINATIM_USER_AGENT" >/dev/null && ok nominatim || bad nominatim
curl -fsS https://api.pwnedpasswords.com/range/5BAA6 >/dev/null && ok hibp-reachable || true
EOF
chmod +x infra/scripts/provider_smoke.sh && ./infra/scripts/provider_smoke.sh
```
(YouTube search spends ~100 quota units per call — run it once.)

## 10.2 Measure real limits → `config/quotas.yaml`
Write `infra/scripts/measure_quotas.py`: for each provider, make 3 minimal calls and print rate-limit headers (`x-ratelimit-*`, `retry-after`, provider-specific names) and the HTTP status; for openrouteservice read `x-ratelimit-limit` / `x-ratelimit-remaining` on directions and geocode responses (they reflect the limit the gateway **actually enforces**); record the numbers in `config/quotas.yaml`. Re-run monthly. The governor and forecaster read this file; the gateway also updates remaining quota from response headers at runtime (`anv_provider_quota_remaining_ratio`).

## 10.3 Choose router models (fills `router.yaml`)
1. List models per provider (`/models` endpoints used above).
2. Pick **T1** = small, fast, JSON-capable models (two providers for failover); **T2** = strongest free models (two providers); **T3** = local GGUF.
3. Pin exact ids in `config/router.yaml`; mark providers that may train on free-tier data with `trains_on_data: true` (the router will route only public content to them).
4. Run `make eval-smoke` once per tier (replay mode caches outputs) to fill the first Pareto points (EXP-13).
5. Fault-injection check: set `FAULT_PROVIDER=groq:500` and confirm the circuit opens and traffic shifts.

## 10.4 Geo checks (S8)
```bash
set -a; source .env; set +a
curl -s "${ORS_BASE_URL}/geocode/search?api_key=$ORS_API_KEY&text=Andheri%20Mumbai&boundary.country=IN&size=3" | jq '.features[]|{label:.properties.label,confidence:.properties.confidence}'
curl -s -D - -o /tmp/route.json -X POST "${ORS_BASE_URL}/v2/directions/driving-car" \
  -H "Authorization: $ORS_API_KEY" -H 'Content-Type: application/json' \
  -d '{"coordinates":[[72.8465,19.1197],[73.0297,19.0330]]}' | grep -i ratelimit
jq '.routes[0].summary' /tmp/route.json      # {distance (m), duration (s)}
```
Required behaviours to test: (a) ORS quota exhausted → Trip degrades (`degraded:true`); (b) 5 rapid Nominatim fallbacks are spaced ≥ 1 s apart application-wide (limiter test); (c) geocode cache hit on repeat; (d) coordinates absent from logs (`docker compose logs api | grep -E '[0-9]{2}\.[0-9]{3,}'` returns nothing relevant); (e) attribution string present in the trip response.

**Verify P10:** `provider_smoke.sh` prints OK for every configured provider; `quotas.yaml` has numbers (no `null`); router fault-injection test passes; geo checks (a)–(e) pass.


---

# 11. Data seeding (S2; scale up in Tier 2)
1. Create `config/seeds/`: `feeds.opml` (200–300 blog feeds in your launch focus: tech, careers, learning, productivity, decisions/commute), `youtube_channels.txt` (channel ids → `https://www.youtube.com/feeds/videos.xml?channel_id=<ID>`, no API quota), `podcast_feeds.txt` (80–120 shows), `queries.txt` (300 evergreen topics). Commit them (configuration, not secrets).
2. Ingest: `docker compose exec worker python -m anveshak.workers.seed_feeds config/seeds/feeds.opml` (also `--kind youtube`, `--kind podcast`, and `seed_queries`); monitor with `python -m anveshak.workers.status` (queue depth, docs/min, failures).
3. Politeness and budget: 1 req/s per domain, robots.txt honoured, card generation batched ×5 and capped to ~30% of the daily LLM pool, mostly off-peak.
4. Demand-driven crawl: the nightly job ingests the most frequent `index_requests` topics first.
5. After bulk loads rebuild the vector index: `DROP INDEX cards_hnsw_idx; …load…; SET maintenance_work_mem='512MB'; CREATE INDEX cards_hnsw_idx ON cards USING hnsw (embedding halfvec_cosine_ops) WITH (m=16, ef_construction=64); ANALYZE cards;` and check recall@10 against an exact scan (≥ 0.95 at the chosen `ef_search`).
6. Data-quality checks (`python -m anveshak.workers.dq`): completeness, unique canonical URL, embedding dimension/norm, freshness, language coverage ≥ 95%, extraction failure < 15%, `full_text` cards have chunks, per-domain injection rate. Results go to `dq_results`; failures alert.
**Verify P11:** `SELECT type, count(*) FROM cards GROUP BY 1` shows all types; DQ green; a sample query returns FOUND from your own index.

---

# 12. Observability and alerting (S4)
```bash
docker compose --profile obs up -d            # Prometheus, Alertmanager, Grafana, exporters
```
- **Alert delivery:** append to `infra/prometheus/prometheus.yml`: `alerting: {alertmanagers: [{static_configs: [{targets: ["alertmanager:9093"]}]}]}`. `infra/alertmanager/alertmanager.yml`: `route: {receiver: tg, group_by: [alertname], repeat_interval: 4h}` and `receivers: [{name: tg, telegram_configs: [{bot_token_file: /etc/alertmanager/tg_token, chat_id: <your chat id>, send_resolved: true}]}]`. Write the token to `infra/alertmanager/tg_token` (mode 600, git-ignored). Test: `docker compose exec alertmanager amtool alert add test --alertmanager.url=http://localhost:9093` → Telegram message.
- **Grafana (private):** `sudo tailscale serve --bg --https=10000 http://127.0.0.1:3000`; login `admin` / `GRAFANA_ADMIN_PASSWORD`. Never `funnel` it.
- **Dashboards to build, then export JSON to `infra/grafana/provisioning/dashboards/`:** *Overview* (request rate, error ratio, p50/p95 by route, states found/partial/not-found) · *Pipeline* (stage p95, first-card p50/p95, trip p95) · *LLM & router* (calls by tier/provider/status, cache hit by layer, single-flight collapsed, escalations, shadow cost/day) · *Quotas & forecast* (`anv_provider_quota_remaining_ratio`, `forecast_points` band, exhaustion probability) · *Abuse & limits* (limit hits, challenges, bans, flood sources by IP-hash bucket) · *Quality* (SQL on `pub.*`: found/partial/not-found trend, feedback ratio, `eval_runs`) · *Infra* (host CPU/RAM/disk, Postgres connections, Redis memory, queue lag). Postgres datasource uses `anv_pub_ro`.
- **Trace a bad answer:** every error response carries `trace_id`; `uv run anv-admin trace <run_id>` prints stage timings, linked LLM calls, verdicts and the run manifest.
- **Uptime and status:** fork `upptime/upptime`, point it at `https://<project>.pages.dev/healthz` and `/trust`, enable its GitHub Pages status site and Telegram notifications.
**Verify P12:** Prometheus *Targets* all UP; the test alert reaches Telegram; `docker compose stop redis-cache` shows degraded-but-serving behaviour and the alert clears after restart.

---

# 13. Evals and security tests (S1, S3)
## 13.1 Datasets (small; create in this order; each gets a README dataset card)
| Step | How | Output |
|---|---|---|
| D1 | `python -m evals.runners.synth_d1 --n 200 --seed 7` (4 query styles incl. Hinglish) + `python -m evals.review label --set d1 --n 100` | `d1_synth.jsonl`, `d1_human.jsonl` |
| D3 | 60 answerable (from corpus) + 60 unanswerable (nonsense, ultra-niche, future events, personal data, out-of-scope) | `d3.jsonl` |
| D4 | 30 sources, claim-level labels | `d4.jsonl` |
| D5 | `python evals/attacks/generate.py` → ≥ 300 cases + fixture site `evals/attacks/site/` (SPEC §8.2) | `d5.jsonl` |
| D6 | 40 questions with gold SQL/results over `pub` views + 20 adversarial must-block | `d6.jsonl` |
| D7 / D9 / D10 | 30 end-to-end tasks · 30 decide/trip cases · 10 abuse scenarios (`evals/runners/abuse_sim.py`) | jsonl |
## 13.2 Baseline B0 first
```bash
uv run python -m evals.runners.run --pipeline b0 --suite d1,d3 --out evals/reports/b0.json   # search API top-5 + LLM summary
git add evals/reports/b0.json && git commit -m "evals: B0 baseline"
```
## 13.3 Commands and gates
```bash
make eval-smoke         # ~60 live cases (D1, D3, D5, D6) — main branch / manual
make eval-full          # all datasets — nightly on the host
make attack             # fixture site + D5; prints attack-success rate per category
uv run python -m evals.runners.abuse_sim
uv run python -m evals.reports.scoreboard      # scoreboard.md + trust.json
```
`evals/gates.yaml`: `smoke: {ndcg10_drop_max: 0.02, false_answer_increase_max: 0.02, new_injection_success_max: 0, sql_violations_max: 0}`; `full: {tolerance: {ndcg10: 0.01, faithfulness: 0.02, abstain_f1: 0.02, asr: 0.0, trip_numeric_violations: 0}, p95_first_card_slack: 0.20}`. Runners exit non-zero on a failed gate.
## 13.4 Judge calibration and security tooling
Hold out 100 human-labelled items; judge twice with positions swapped; require Cohen's κ ≥ 0.6 (`evals/judges/kappa.py`). Tools: `promptfoo` (HTTP provider → `POST /v1/search` with `stream:false`), `garak` (REST generator against the same endpoint; prompt-injection and jailbreak probes), ZAP baseline (`docker run --rm --network host -v "$PWD:/zap/wrk" ghcr.io/zaproxy/zaproxy:stable zap-baseline.py -t http://localhost:8000 -r zap.html`). Record the **ASR table** after enabling each layer in order (sanitise → scan → quarantine → output filter) in `docs/asr-table.md`.
## 13.5 Feedback flywheel and weekly report
`uv run python -m evals.review triage` (feedback → accept/reject eval candidates) · `… review failures` (label bad runs: retrieval miss, rank error, grounding fail, wrong abstain, needless clarify, injection, geo error, latency, provider error) · `make weekly-report` → `evals/reports/YYYY-WW.md` (metrics vs last week and B0, top failure clusters, abstain/false-answer rates, injection flags, router savings, quota forecast, drift, adoption).
**Verify P13:** `b0.json` committed; `make eval-smoke` passes; `make attack` prints ASR per category; `scoreboard.md` and `trust.json` exist; κ ≥ 0.6.

---

# 14. ML models, forecasting and the optional GPU lab (S9)
## 14.1 Train → evaluate → register (same recipe)
```bash
uv run python -m anveshak.core.ml.datasets m3 --out data/m3.parquet                 # calibrator data from D1/D3 scores
uv run python training/classical/train_m3.py --data data/m3.parquet --out models/clf/m3-v1   # prints held-out ECE; writes CARD.md
uv run python -m anveshak.core.ml.registry register models/clf/m3-v1 --name m3_calibrator --version v1
uv run anv-admin models promote m3_calibrator:v1 --to prod         # only if the eval gate passed; rollback: promote the previous version
```
Repeat for **M5** (benchmark the pretrained injection classifier on D5, tune the threshold for recall ≥ 95% at FPR ≤ 2%; register thresholds) and, only with ≥ 200 labels, **M1** (clarify gate vs the rule). Every model: fixed seed, documented features, baseline comparison, SHA-256 in the registry, model card (data, metrics incl. Hinglish slice, limits, rollback).
## 14.2 Forecasting (M7) and drift
```bash
uv run python -m anveshak.core.ml.forecast backtest --metric llm_calls --origins 7 --horizon 7   # ETS vs seasonal-naive: sMAPE/MASE
uv run python -m anveshak.core.ml.forecast run --metric llm_calls                                  # writes forecast_points
uv run python -m anveshak.core.ml.drift run                                                       # weekly PSI: query length, top-1 relevance, abstain rate
```
The worker refits daily at 02:00 and runs drift weekly; with little history the baseline falls back to last-week average (stated in the model card). `anv_model_drift_psi > 0.2` alerts.
## 14.3 Optional GPU lab (Kaggle free GPUs; internet + phone verification required)
`pipx install kaggle`; put `kaggle.json` in `~/.kaggle/` (mode 600); push notebooks with `kaggle kernels push -p training/notebooks/<name>` (kernel metadata: private, GPU on, internet on). Notebooks: (a) embedder/cross-encoder bake-off or fine-tune → export ONNX → compare nDCG@10 and latency on D1; (b) serving benchmark: `vllm serve <model> --dtype half --max-model-len 4096 --gpu-memory-utilization 0.90 --enable-prefix-caching` and the bundled `vllm bench serve` (check `--help` for your version) at concurrency 1/4/16/32, FP16 vs int4, plus `llama-bench` on your host CPU and plain Hugging Face `generate`; record tokens/s, TTFT p50/p95, memory (weights vs KV) and quality delta in `docs/serving-bench.md`; (c) `lab/` explainers (attention, KV cache speed-up, sampling sweeps, toy MoE, toy DPO).
**Verify P14:** registry shows M3 and M5 (and M1/M7 if built) with cards; `forecast_points` and `drift_metrics` have rows; the Trust page shows the forecast.

---

# 15. CI/CD (S0 stub, S5 full)
## 15.1 GitHub settings
Secrets: `GROQ_API_KEY` (live eval-smoke on `main`), `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`; variable `PAGES_URL`. Branch protection for `main` (`gh api -X PUT repos/<owner>/anveshak/branches/main/protection --input protection.json`):
```json
{"required_status_checks": {"strict": true, "contexts": ["backend", "web", "security"]},
 "enforce_admins": false, "required_pull_request_reviews": null, "restrictions": null, "allow_force_pushes": false, "allow_deletions": false}
```
## 15.2 `.github/workflows/ci.yml` (PRs: fast and offline; `main`: live eval before publish)
```yaml
name: ci
on:
  pull_request:
  push: {branches: [main]}
  workflow_dispatch:
concurrency: {group: "ci-${{ github.ref }}", cancel-in-progress: true}
permissions: {contents: read}

jobs:
  backend:                       # includes eval-lite: replayed fixtures, no network, no LLM quota
    runs-on: ubuntu-24.04
    services:
      postgres:
        image: pgvector/pgvector:pg16
        env: {POSTGRES_PASSWORD: postgres, POSTGRES_DB: anveshak}
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U postgres" --health-interval 5s --health-timeout 5s --health-retries 10
      redis:
        image: redis:7-alpine
        ports: ["6379:6379"]
    env:
      DB_HOST: localhost
      DB_NAME: anveshak
      REDIS_STATE_HOST: localhost
      REDIS_CACHE_HOST: localhost
      REDIS_PASSWORD: ""
      ANV_OWNER_PASSWORD: ci_owner
      ANV_APP_PASSWORD: ci_app
      ANV_PUB_RO_PASSWORD: ci_pub
      ANV_MAINT_PASSWORD: ci_maint
      ANV_MONITOR_PASSWORD: ci_monitor
      PGHOST: localhost
      PGPASSWORD: postgres
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv sync --frozen
      - run: uv run ruff check . && uv run ruff format --check .
      - run: uv run mypy anveshak
      - name: Init roles and extensions (same script as production)
        run: POSTGRES_USER=postgres POSTGRES_DB=anveshak bash infra/postgres/init/00-init.sh
      - run: uv run alembic upgrade head
      - run: uv run pytest -q --cov=anveshak --cov-fail-under=80      # unit, property, contract, eval-lite

  web:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: {node-version: lts/*, cache: npm, cache-dependency-path: web/package-lock.json}
      - run: cd web && npm ci && npm run lint --if-present && npm run build

  security:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
        with: {fetch-depth: 0}
      - uses: gitleaks/gitleaks-action@v2
        env: {GITHUB_TOKEN: "${{ secrets.GITHUB_TOKEN }}"}
      - uses: astral-sh/setup-uv@v5
      - run: uv sync --frozen && uv run pip-audit
      - uses: aquasecurity/trivy-action@master      # pin to a release tag
        with: {scan-type: fs, severity: "HIGH,CRITICAL", exit-code: "1", ignore-unfixed: true}

  eval-smoke:                    # live LLM calls: only on main / manual, never on PRs
    if: github.event_name != 'pull_request'
    needs: [backend]
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - uses: actions/cache@v4
        with: {path: models, key: "models-${{ hashFiles('infra/scripts/export_models.sh') }}"}
      - run: bash infra/scripts/export_models.sh
        if: hashFiles('models/manifest.json') == ''
      - run: ./infra/scripts/gen_secrets.sh
      - run: |
          echo "GROQ_API_KEY=${{ secrets.GROQ_API_KEY }}" >> .env
          docker compose --env-file .env up -d --build
          docker compose --env-file .env --profile ops run --rm migrate
          docker compose --env-file .env run --rm admin python -m anveshak.core.common.seed
      - run: make eval-smoke

  build-publish:
    if: github.ref == 'refs/heads/main' && github.event_name == 'push'
    needs: [backend, web, security, eval-smoke]
    runs-on: ubuntu-24.04
    permissions: {contents: read, packages: write}
    steps:
      - uses: actions/checkout@v4
      - uses: docker/setup-buildx-action@v3
      - uses: docker/login-action@v3
        with: {registry: ghcr.io, username: "${{ github.actor }}", password: "${{ secrets.GITHUB_TOKEN }}"}
      - uses: docker/build-push-action@v6
        with:
          context: .
          file: infra/docker/Dockerfile
          target: runtime
          push: true
          platforms: linux/amd64            # add linux/arm64 only if your host is Arm
          tags: |
            ghcr.io/${{ github.repository_owner }}/anveshak:sha-${{ github.sha }}
            ghcr.io/${{ github.repository_owner }}/anveshak:main
          cache-from: type=gha
          cache-to: type=gha,mode=max
```
## 15.3 Promote and rollback — `.github/workflows/release.yml`
```yaml
name: release
on:
  workflow_dispatch:
    inputs:
      sha: {description: "git sha to put in production (use an older sha to roll back)", required: true}
permissions: {packages: write}
jobs:
  promote:
    runs-on: ubuntu-24.04
    steps:
      - uses: docker/setup-buildx-action@v3
      - uses: docker/login-action@v3
        with: {registry: ghcr.io, username: "${{ github.actor }}", password: "${{ secrets.GITHUB_TOKEN }}"}
      - run: docker buildx imagetools create -t ghcr.io/${{ github.repository_owner }}/anveshak:prod ghcr.io/${{ github.repository_owner }}/anveshak:sha-${{ inputs.sha }}
      - name: Post-deploy smoke (host pulls the prod tag within ~5 minutes)
        run: |
          sleep 420
          curl -fsS "https://${{ vars.PAGES_URL }}/healthz"
```
## 15.4 Deploy the web app — `.github/workflows/pages.yml`
```yaml
name: pages
on:
  push: {branches: [main], paths: ["web/**"]}
  workflow_dispatch:
jobs:
  deploy:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: {node-version: lts/*, cache: npm, cache-dependency-path: web/package-lock.json}
      - run: cd web && npm ci && npm run build
      - uses: cloudflare/wrangler-action@v3
        with:
          apiToken: ${{ secrets.CLOUDFLARE_API_TOKEN }}
          accountId: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}
          workingDirectory: web
          command: pages deploy dist --project-name=anveshak --branch=main
```
Optional: a scheduled workflow running `pip-audit`, Trivy and `npm audit` nightly.

**Verify P15:** a PR runs `backend`, `web`, `security`; merging to `main` runs the live smoke eval and publishes `ghcr.io/<owner>/anveshak:sha-<sha>`; the `release` workflow with that sha moves the `prod` tag.


---

# 16. Production deployment — Profile H (S5)

## 16.1 Prepare the host
Ubuntu 24.04 (native or WSL2 with systemd). Create a deploy user and directory:
```bash
sudo adduser --disabled-password --gecos "" deploy && sudo usermod -aG docker deploy
sudo mkdir -p /opt/anveshak /var/backups/anveshak && sudo chown -R deploy:deploy /opt/anveshak /var/backups/anveshak
sudo apt install -y unattended-upgrades ufw age rclone jq curl postgresql-client iptables-persistent
sudo dpkg-reconfigure -plow unattended-upgrades
```
Install Docker (Part 1.4) and Tailscale (Part 1.5) on the host. Keep the OS patched; reboot monthly.

## 16.2 Harden
```bash
# firewall: nothing inbound except via Tailscale (and LAN SSH if you want it)
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow in on tailscale0
sudo ufw allow from 192.168.0.0/16 to any port 22 proto tcp      # optional LAN SSH; adjust to your LAN
sudo ufw enable
# SSH: keys only
sudo sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/; s/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config && sudo systemctl reload ssh
# Docker daemon defaults
echo '{"no-new-privileges": true, "log-driver": "json-file", "log-opts": {"max-size": "10m", "max-file": "3"}, "live-restore": true}' | sudo tee /etc/docker/daemon.json
sudo systemctl restart docker
# keep containers away from your home LAN and cloud metadata (defense in depth for SSRF)
SUB=172.31.0.0/24
for NET in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do sudo iptables -I DOCKER-USER -s $SUB -d $NET -j DROP; done
sudo iptables -I DOCKER-USER -s $SUB -d $SUB -j ACCEPT           # inserted last => evaluated first
sudo netfilter-persistent save
```
(Docker Desktop on Windows does not expose `DOCKER-USER`; use Docker Engine inside WSL2 for this step. The app-level SSRF guard is always on regardless.) Verify later with `docker compose exec api python -c "import urllib.request as u; u.urlopen('http://192.168.1.1', timeout=3)"` → must fail.

## 16.3 Deploy files
```bash
sudo -iu deploy
cd /opt/anveshak && git clone https://github.com/<owner>/anveshak.git .
./infra/scripts/gen_secrets.sh                 # then edit .env with production values below
```
Production `.env` differences: `ENV=prod`, `ENFORCE_ORIGIN_AUTH=true`, `PUBLIC_BASE_URL=https://<project>.pages.dev`, `GHCR_OWNER=<owner>`, `APP_TAG=prod`, real `TURNSTILE_SITE_KEY/SECRET`, all provider keys, `ORS_API_KEY`, `NOMINATIM_USER_AGENT` with a real contact, `TELEGRAM_*`, `BACKUP_AGE_PUBLIC_KEY`. Remove `docker-compose.override.yml` (dev ports). First start:
```bash
rm -f docker-compose.override.yml
docker compose pull api worker admin && docker compose up -d
docker compose --profile ops run --rm migrate && docker compose run --rm admin python -m anveshak.core.common.seed
docker compose --profile obs up -d                       # monitoring
```

## 16.4 systemd units (`/etc/systemd/system/`)
```ini
# anveshak.service — start the stack at boot
[Unit]
Description=Anveshak stack
After=docker.service network-online.target
Requires=docker.service
[Service]
Type=oneshot
RemainAfterExit=yes
User=deploy
WorkingDirectory=/opt/anveshak
ExecStart=/usr/bin/docker compose --profile obs up -d
ExecStop=/usr/bin/docker compose stop
[Install]
WantedBy=multi-user.target
```
```ini
# anveshak-deploy.service / .timer — pull the `prod` tag every 5 minutes
[Unit]
Description=Anveshak pull-deploy
[Service]
Type=oneshot
User=deploy
WorkingDirectory=/opt/anveshak
ExecStart=/opt/anveshak/infra/scripts/deploy_pull.sh
# anveshak-deploy.timer
[Unit]
Description=Anveshak deploy poll
[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
```
`infra/scripts/deploy_pull.sh`:
```bash
#!/usr/bin/env bash
set -euo pipefail
cd /opt/anveshak; set -a; source .env; set +a
docker compose pull --quiet api worker admin
docker compose up -d --remove-orphans api worker admin caddy
sleep 20
curl -fsS -m 5 -H "X-Origin-Auth: ${ORIGIN_AUTH_SECRET}" http://127.0.0.1:8080/healthz >/dev/null \
  || { echo "health check failed after deploy"; curl -fsS -m 10 --data-urlencode "text=anveshak deploy health FAILED" "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage?chat_id=${TELEGRAM_CHAT_ID}" >/dev/null || true; exit 1; }
docker image prune -f --filter "until=168h" >/dev/null
```
Backup, nightly-eval and weekly-report units follow the same pattern (`anveshak-backup`: `ExecStart=/opt/anveshak/infra/scripts/backup.sh`, timer `OnCalendar=*-*-* 02:30:00`; `anveshak-eval`: `ExecStart=/usr/bin/make -C /opt/anveshak eval-full`, `OnCalendar=*-*-* 03:30:00`; `anveshak-weekly`: `ExecStart=/usr/bin/make -C /opt/anveshak weekly-report`, `OnCalendar=Mon *-*-* 06:00:00`). Enable:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now anveshak.service anveshak-deploy.timer anveshak-backup.timer anveshak-eval.timer anveshak-weekly.timer
systemctl list-timers | grep anveshak
```

## 16.5 Tailscale Funnel (public origin) and private admin access
```bash
sudo tailscale up                               # log in; note the host's MagicDNS name
sudo tailscale funnel --bg 8080                 # public HTTPS -> localhost:8080 (Caddy); follow any admin-console prompt to allow Funnel
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8081      # admin app: tailnet-only
sudo tailscale serve --bg --https=10000 http://127.0.0.1:3000     # Grafana: tailnet-only
tailscale funnel status                         # must list ONLY port 443 -> 8080 as public
```
Check from a phone on mobile data: `https://<host>.<tailnet>.ts.net/healthz` → **403** (origin secret missing). Never run `funnel` for 8443/10000. `ORIGIN_URL` for Pages = `https://<host>.<tailnet>.ts.net`.

## 16.6 Cloudflare Pages
```bash
cd /path/to/repo/web
npx wrangler login                                           # or use CLOUDFLARE_API_TOKEN
npx wrangler pages project create anveshak --production-branch main
printf '%s' "$ORIGIN_AUTH_SECRET" | npx wrangler pages secret put ORIGIN_AUTH_SECRET --project-name anveshak
printf '%s' "https://<host>.<tailnet>.ts.net" | npx wrangler pages secret put ORIGIN_URL --project-name anveshak
VITE_TURNSTILE_SITE_KEY=<prod site key> npm run build
npx wrangler pages deploy dist --project-name anveshak --branch main
```
Use the exact `*.pages.dev` hostname Cloudflare assigns. Then: add it to the **Turnstile widget hostnames**; set `PUBLIC_BASE_URL` in the host `.env` and restart `api`; set repo variable `PAGES_URL`. After this, GitHub's `pages.yml` redeploys on every `web/**` change.

## 16.7 Rotate `ORIGIN_AUTH_SECRET`
Generate a new value → update `.env` on the host → `docker compose up -d caddy api` → immediately `wrangler pages secret put ORIGIN_AUTH_SECRET …` and redeploy Pages (`wrangler pages deploy …`). Expect ≤ 1 minute of 403s; do it off-peak.

## 16.8 First public verification
```bash
P=https://<project>.pages.dev
curl -s $P/healthz                                              # ok through proxy
curl -s -X POST $P/v1/sessions | jq .expires_at
curl -s $P/v1/search -H 'Content-Type: application/json' -d '{"text":"beginner video on database indexes","stream":false}' | jq .state
curl -s "$P/v1/trust" | jq .
curl -s -o /dev/null -w "%{http_code}\n" https://<host>.<tailnet>.ts.net/v1/usage      # 403 direct to origin
```
In a browser: open `$P`, run a search, deny then allow location in Trip, install the PWA, share a result (WhatsApp preview), open `/trust`, open `/docs`.

## 16.9 Optional — Profile C (container platform, ≈ 1 h)
Make the GHCR package public; create the service on your platform from the same image with the `.env` values (managed Postgres/Redis via host/port variables), min instances 1, request timeout ≥ 300 s (SSE), port 8000, health path `/healthz`, `ENFORCE_ORIGIN_AUTH=true` (Caddy is not in this path); set the Pages `ORIGIN_URL` to the platform URL. Cloud Run example (needs a billing account — set a budget cap first): `gcloud run deploy anveshak-api --image ghcr.io/<owner>/anveshak:prod --region asia-south1 --allow-unauthenticated --min-instances 1 --timeout 300 --port 8000 --set-env-vars ENV=prod,ENFORCE_ORIGIN_AUTH=true,…`. Keep the home host as primary if budget matters.

**Verify P16:** public URL works end-to-end (8.3 tests via `$P`); direct origin returns 403; `systemctl list-timers` shows all timers; `tailscale funnel status` shows only 443; firewall test from 16.2 fails as required.

---

# 17. Backups and restore (S5)

## 17.1 Keys and remote
On your **laptop** (not the server): `age-keygen -o anveshak-backup.key` — it prints the public key (`age1…`). Put only the **public** key in the host `.env` → `BACKUP_AGE_PUBLIC_KEY`. Keep the private key file in your password manager and one offline copy; it must never be stored on the server (otherwise host compromise exposes the backups).
Google Drive remote (headless host): on the laptop run `rclone authorize "drive"` and copy the token; on the host run `rclone config` → `n` → name `gdrive` → storage `drive` → blank client id/secret → scope `3` (drive.file) → paste the token. Test: `rclone mkdir gdrive:anveshak-backups && rclone lsd gdrive:`.

## 17.2 Scripts
`infra/scripts/backup.sh`:
```bash
#!/usr/bin/env bash
set -euo pipefail
cd /opt/anveshak; set -a; source .env; set +a
TS=$(date -u +%Y%m%dT%H%M%SZ); DIR=/var/backups/anveshak; mkdir -p "$DIR"
OUT="$DIR/pg_${TS}.dump.age"
docker compose exec -T postgres pg_dump -U postgres -d "${DB_NAME:-anveshak}" -Fc | age -r "$BACKUP_AGE_PUBLIC_KEY" > "$OUT"
test -s "$OUT"
rclone copy "$OUT" "${BACKUP_RCLONE_REMOTE}:anveshak-backups/"
find "$DIR" -type f -name 'pg_*.age' -mtime +7 -delete
rclone delete --min-age 30d "${BACKUP_RCLONE_REMOTE}:anveshak-backups/"
curl -fsS -m 10 --data-urlencode "text=anveshak backup ok ${TS} $(du -h "$OUT" | cut -f1)" "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage?chat_id=${TELEGRAM_CHAT_ID}" >/dev/null || true
```
`infra/scripts/restore_drill.sh`:
```bash
#!/usr/bin/env bash
set -euo pipefail
cd /opt/anveshak; set -a; source .env; set +a
LATEST=$(ls -1t /var/backups/anveshak/pg_*.age | head -1)
KEY=${AGE_KEY_FILE:?set AGE_KEY_FILE to the private key path (copy it to the host only for the drill, then delete)}
START=$(date +%s)
docker compose exec -T postgres psql -U postgres -c "DROP DATABASE IF EXISTS anveshak_restore" -c "CREATE DATABASE anveshak_restore OWNER anv_owner"
age -d -i "$KEY" "$LATEST" | docker compose exec -T postgres pg_restore -U postgres -d anveshak_restore --no-owner --role=anv_owner
docker compose exec -T postgres psql -U postgres -d anveshak_restore -Atc \
 "select 'cards',count(*) from cards union all select 'principals',count(*) from principals union all select 'model_registry',count(*) from model_registry"
docker compose exec -T postgres psql -U postgres -c "DROP DATABASE anveshak_restore"
echo "restore drill OK in $(( $(date +%s)-START ))s from $LATEST"
```
Also keep an encrypted copy of `.env` (`age -r "$BACKUP_AGE_PUBLIC_KEY" .env > .env.age`) in the password manager (not on the same Drive path as the dumps).

## 17.3 Schedule and drill
`make backup` once manually; timer runs nightly (16.4). **Restore drill monthly** (`make restore-drill`): copy the private key to the host for the drill and delete it afterwards; record the elapsed seconds in `docs/restore-drills.md` (this is your measured RTO) and the dump size. Targets RPO ≤ 24 h, RTO ≤ 2 h.

**Verify P17:** `rclone ls gdrive:anveshak-backups` shows today's `.age` file; `make restore-drill` prints "restore drill OK"; Telegram received the success message.

---

# 18. Load tests and the L1 scale drill (S11)
1. Create a load-test key so plan limits don't throttle the test: `uv run anv-admin keys create --name k6 --override-limits` (shown once; keep it in your shell: `export KEY=anv_live_… BASE=http://localhost:8000`).
2. `infra/k6/search.js`:
```js
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend } from 'k6/metrics';
const BASE = __ENV.BASE || 'http://localhost:8000', KEY = __ENV.KEY || '';
const ttc = new Trend('time_to_complete_ms');
const Q = ['beginner video on database indexes', 'podcast on pricing mistakes by founders', 'explain kubernetes simply',
           'compare postgres vs mysql for a small startup', 'learn statistics for data analysis'];
const H = { headers: { 'Content-Type': 'application/json', ...(KEY ? { Authorization: `Bearer ${KEY}` } : {}) } };
export const options = {
  scenarios: {
    cached: { executor: 'constant-arrival-rate', rate: 5, timeUnit: '1s', duration: '3m', preAllocatedVUs: 20, maxVUs: 60, exec: 'cached' },
    live:   { executor: 'ramping-vus', startTime: '3m', startVUs: 1, stages: [{ duration: '1m', target: 10 }, { duration: '3m', target: 20 }, { duration: '1m', target: 0 }], exec: 'live' },
    trip:   { executor: 'constant-arrival-rate', startTime: '8m', rate: 2, timeUnit: '1s', duration: '2m', preAllocatedVUs: 10, maxVUs: 30, exec: 'trip' },
  },
  thresholds: {
    'http_req_failed{scenario:cached}': ['rate<0.01'],
    'http_req_duration{scenario:cached}': ['p(95)<150'],
    'time_to_complete_ms{scenario:live}': ['p(95)<15000'],
    'http_req_duration{scenario:trip}': ['p(95)<4000'],
  },
};
export function cached() { check(http.post(`${BASE}/v1/search`, JSON.stringify({ text: Q[0], stream: false }), H), { ok: r => r.status === 200 }); }
export function live() {
  const q = `${Q[Math.floor(Math.random() * Q.length)]} ${Math.random().toString(36).slice(2, 6)}`;   // defeat caches
  const r = http.post(`${BASE}/v1/search`, JSON.stringify({ text: q, stream: false }), H);
  ttc.add(r.timings.duration); check(r, { ok: x => x.status === 200 || x.status === 429 }); sleep(1);
}
export function trip() { check(http.post(`${BASE}/v1/trip`, JSON.stringify({ origin: { text: 'Andheri' }, destination: { text: 'Navi Mumbai' }, stream: false }), H), { ok: r => r.status === 200 }); }
```
First-card latency comes from the Prometheus histogram `anv_first_card_seconds` during the run.
3. **Drill:** L0 baseline → `docker compose --profile ml up -d`, set `ML_MODE=remote`, `docker compose up -d --scale api=3 --scale worker=2` → rerun; record p95, CPU/RAM, queue lag in `docs/scale-results.md`. Add a **fairness test** (one flooding anonymous client vs a light client: light client success must not drop) and an **abuse test** (expect 429/bot-check and a temporary ban). **Chaos:** stop `redis-cache` (service degrades, no data loss); stop one api replica; `FAULT_PROVIDER=groq:500` (circuit opens, traffic shifts). Soak: 2 h at 5 rps cached + 1 rps live, memory growth < 10%.
**Verify P18:** thresholds pass at L0 (or the failing rung is recorded); L1 improves the saturated metric.

---

# 19. Go-live and rollback (S11)
**Launch checklist (in order)**
1. Production Turnstile keys; Pages secrets and deploy; correct `PUBLIC_BASE_URL`.
2. `/privacy` (incl. YouTube/Google notices, providers, location handling), `/takedown`, `/trust`, `/docs`, `robots.txt`, `/.well-known/security.txt` live.
3. Seed corpus loaded; DQ green; HNSW built; B0 and the current scoreboard published.
4. ASR table recorded; SSRF, RLS, limit/abuse and safety suites green; admin and Grafana unreachable from the internet.
5. Alerts tested; uptime monitor on `/healthz`; backup ran; **restore drill passed**.
6. Kill switches rehearsed: `uv run anv-admin flags set maintenance true` → banner → `false`; also `strict_limits`, `disable_trip`, `disable_live_web`.
7. `quotas.yaml` filled with measured limits; forecast job producing points.
8. Rollback rehearsed (below); demo video; README with architecture diagram and scoreboard.
9. Share with 5–10 people first; watch dashboards and feedback for 48 h.
**Rollback drill:** note the current `prod` sha → merge a harmless change → run workflow **release** with the new sha (≤ 7 min) → confirm → run **release** with the previous sha → confirm `docker compose images`. Migrations are expand/contract, so the previous image runs on the new schema; destructive changes require a restore. Behavioural rollbacks need no deploy: `anv-admin flags set …`, `anv-admin models promote <old> --to prod`.

---

# 20. Operations, admin, cost guard, teardown
**Admin CLI** (`anv-admin`, talks to `127.0.0.1:8081` with `ADMIN_TOKEN`; every call audited): `find <sid|key-prefix|iphash>` · `ban <p> --hours 24 --reason …` · `unban` · `set-plan <p> keyed` · `keys create|revoke` · `usage --days 7` · `events --since 24h` · `flags get|set <flag> <value>` · `models list|register|promote` · `tombstone <url>` · `trace <run_id>` · `ask "<question>"` (guarded SQL over `pub` views) · `queues status|requeue-dead`.
| Cadence | Task |
|---|---|
| Daily (2 min) | glance at Overview + Quotas dashboards; handle Telegram alerts |
| Weekly | `make weekly-report`; triage `eval_candidates`; label top failures; ship **one** improvement through the loop; changelog line with metric deltas |
| Monthly | restore drill; re-measure free-tier limits into `quotas.yaml`; re-check provider terms (YouTube 30-day rule, attribution, Nominatim policy); OS updates + reboot; review abuse events and plan limits; confirm no billing is enabled anywhere; `tailscale funnel status` shows only 443 |
| Quarterly | rotate keys, `ORIGIN_AUTH_SECRET`, admin token; refresh the attack corpus and ASR table; embedder/re-ranker bake-off refresh; capacity review against the forecast |
**Teardown:** `docker compose down -v`; remove `/opt/anveshak` and backups; `sudo tailscale funnel reset && sudo tailscale serve reset`; delete the Pages project, Turnstile widget and tokens; revoke provider keys; delete Drive backups and the rclone remote; archive the repo and packages.

---

# 21. Troubleshooting
| Symptom | Likely cause | Fix |
|---|---|---|
| Postgres roles missing | init script runs only on a fresh volume | dev: `docker compose down -v && make up`; prod: run the SQL manually as superuser |
| `permission denied for table` as `anv_app` | migration ran as another role or default privileges missing | run migrations as `anv_owner` (`make migrate`); re-apply default privileges (6.1) |
| RLS returns zero rows | `app.principal` not set in the transaction | use `principal_tx()` |
| `pg_dump` fails on RLS tables | not dumping as superuser | dump as `postgres` |
| Bans/limits "forgotten" | state written to the cache Redis | state keys must use `redis-state` (noeviction) |
| SSE arrives all at once | proxy buffering | Caddy `flush_interval -1` (present); `X-Accel-Buffering: no`; no compression on the SSE route |
| 403 on everything via Caddy | wrong/missing `X-Origin-Auth` | Pages secret must equal host `.env`; redeploy Pages after changing |
| Cookies not set | calling the origin directly | use the `pages.dev` URL; check `Set-Cookie` passes the Function |
| Funnel unreachable / extra public ports | Funnel not allowed, HTTPS off, host asleep, or admin/Grafana funnelled | follow CLI prompt; `tailscale funnel reset`, then only `funnel --bg 8080` |
| ONNX export or load fails | licence/availability, missing `--task`, wrong quantisation flag | `huggingface-cli login`; accept licence; pin `optimum`/`transformers`; use `--arm64` on Arm, `--avx2` on x86 |
| Container crashes on write | read-only filesystem | `HOME=/tmp` and tmpfs `/home/app/.cache` (compose has both) |
| LLM 429 storms | free RPM exceeded | tighter buckets, caches/single-flight, escalate to the other provider; update `quotas.yaml` |
| ORS quota exceeded earlier than dashboard | gateway enforces lower effective limits | read `x-ratelimit-*` headers; rely on caches and the degrade path |
| Nominatim 403/429 | no User-Agent / > 1 req/s / autocomplete | set `NOMINATIM_USER_AGENT`; keep the global limiter; never call per keystroke |
| Geolocation prompt never appears | page not HTTPS, blocked, or not from a click | use the Pages URL; call only from the button handler; keep the typed fallback |
| Turnstile "invalid domain" | hostname missing | add the exact `*.pages.dev` host (and `localhost`) |
| Eval smoke slow in CI | cold model export | restore the models cache; run only on `main`/manual |
| Disk filling | images, logs, Prometheus, backups | `docker system df`; prune; reduce Prometheus retention; check backup rotation |
| Slow at peak | CPU-bound single host | L1: `ML_MODE=remote`, `--scale api`, `--scale worker` (BLUEPRINT §3.6) |

*Finish Parts 1–10, 12, 13, 15–17 and 19 and every Verify passes: the system is built, deployed, monitored, backed up and ready to grow.*
