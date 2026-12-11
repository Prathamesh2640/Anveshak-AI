# Prerequisites

## Tools (needed from stage 1)

| Tool | Where | Check |
|---|---|---|
| Git, GitHub CLI (signed in) | Windows | `gh auth status` |
| uv, Python 3.12 | Windows | `uv python find 3.12` |
| Node 22 or newer (stage 3 web app) | Windows | `node -v` |
| WSL2 `Ubuntu-24.04` with Docker Engine and Compose | WSL | `wsl -d Ubuntu-24.04 -- docker compose version` |

Setting up another machine: `wsl --install -d Ubuntu-24.04`, install Docker Engine inside it from Docker's apt
repository, install uv on Windows, then run the check below.

## Daily commands

```powershell
.\scripts\dev.ps1 up      # start Postgres and Redis, keep WSL awake
.\scripts\dev.ps1 check   # prove the environment works
.\scripts\dev.ps1 down    # stop and release memory
```

WSL stops an idle distro even while containers run, so use `up` rather than starting Compose by hand.

## Accounts and keys

None needs a card. Keys go in `.env` (ignored) and a password manager, never in chat, issues or commits. Steps
for each are in `SETUP.md` Part 2.

| Account | Variables | Needed from stage |
|---|---|---|
| GitHub | — | 0 (done) |
| Groq, Google AI Studio | `GROQ_API_KEY`, `GEMINI_API_KEY` | 2 |
| Tavily, Exa | `TAVILY_API_KEY`, `EXA_API_KEY` | 2 |
| Hugging Face | `HF_TOKEN` | 3 |
| Google Cloud (YouTube Data API only, no billing) | `YOUTUBE_API_KEY` | 3 |
| Podcast Index | `PODCAST_INDEX_KEY`, `PODCAST_INDEX_SECRET` | 3 |
| Telegram bot | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | 5 |
| OpenRouter (optional) | `OPENROUTER_API_KEY` | 5 |
| Cloudflare | Turnstile, Pages, Workers AI | 6 |
| Tailscale | — | 6 |
| Google Drive (rclone) | rclone remote | 6 |
| openrouteservice | `ORS_API_KEY`, `ORS_BASE_URL` | 9 |
| Kaggle (optional lab) | `KAGGLE_USERNAME`, `KAGGLE_KEY` | 10 |

## Disk

SETUP asks for 40 GB free. On 2026-12-11: C: 40 GB, D: 32 GB (the WSL disk is on D:). Enough for stages 1 and 2.
Models and images in stage 3 need about 10 GB more.
