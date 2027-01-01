# Anveshak AI (अन्वेषक)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/logo-dark.svg">
    <img src="brand/logo.svg" alt="Anveshak अन्वेषक" width="420">
  </picture>
</p>

[![ci](https://github.com/Prathamesh2640/Anveshak-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/Prathamesh2640/Anveshak-AI/actions/workflows/ci.yml)

Describe what you want in plain words (English, Hindi or Hinglish). Anveshak returns the few best sources,
summarised with verified quotes, or says it could not find a good match. Open web app and API, no login, built to
run on free tiers.

**Code:** <https://github.com/Prathamesh2640/Anveshak-AI>
**App:** <https://anveshak-ai.pages.dev> (planned address, not deployed yet)

**Status:** built and tested, running on the development machine: anonymous sessions, search with quoted summaries
over our own index, the web page, content-safety layers, rate limits and abuse protection, and an admin listener.
Still to come: the public deployment and the remaining modes. Answer quality is still being worked on and has not
been compared with the baseline ([latest numbers](evals/reports/s3.md)).

- [Features built so far](docs/FEATURES.md)
- [Architecture of the proposed system](docs/ARCHITECTURE.md)

## Screenshots

Taken from the app running locally.

![A search, from the question to quoted results](docs/screenshots/demo-search.gif)

| Every claim carries a quote | It says when it has nothing |
|---|---|
| ![Results with quotes](docs/screenshots/results-with-quotes.png) | ![Not found](docs/screenshots/honest-not-found.png) |
| **A question in Hindi** | **Public quality scoreboard** |
| ![Hindi search](docs/screenshots/hindi.png) | ![Trust scoreboard](docs/screenshots/trust-scoreboard.png) |

More: [home](docs/screenshots/home.png), [another search](docs/screenshots/results-css-grid.png),
[history](docs/screenshots/history.png), [phone](docs/screenshots/phone.png).

Monitoring, from a local drill after six sample searches:

| Grafana | Prometheus targets |
|---|---|
| ![Grafana overview](docs/screenshots/grafana-overview.png) | ![Prometheus targets](docs/screenshots/prometheus-targets.png) |

## Going live

The web page is hosted on Cloudflare Pages and the API runs on a laptop behind Tailscale Funnel, so the address stays
the same and searches answer only while the laptop is on. After `dev.ps1 up` and `scripts.models fetch`:

```powershell
.\scripts\live.ps1 go       # first time: set up WSL, open Funnel, publish, deploy, fill the index
.\scripts\live.ps1 status   # what is running, and whether the public address answers
.\scripts\live.ps1 off      # close the public address and stop the containers
.\scripts\live.ps1 on       # start them again and reopen it
```

Backups stay off until `rclone` is configured on the host with a remote named `gdrive` (choose the
`drive.file` scope, so that it can reach only the files it made); `go` and `on` say so.

## Quick start

Windows with WSL2 (`Ubuntu-24.04` with Docker) and [uv](https://docs.astral.sh/uv/):

```powershell
.\scripts\dev.ps1 up
.\scripts\dev.ps1 migrate
.\scripts\dev.ps1 check
uv run uvicorn anveshak.api.main:app
uv run pytest
```

## Environment file

`dev.ps1 up` writes `.env` with generated secrets the first time. After an update that needs new ones
(`IP_HASH_SECRET`, `CANARY_TOKEN_SEED`, `ADMIN_TOKEN`), add them to an existing `.env` without touching any other
line:

```powershell
uv run python scripts/gen_env.py --add-missing
```

## Limits

Every `/v1` route has a rate-limit class; health and metrics have none. A refusal is `429` with `Retry-After` in
seconds and `X-RateLimit-*` headers. Plans are rows in Postgres (seeded by a migration); the rest is in
`config/tenancy.yaml`. The caller's address is the socket's; headers that claim another one are not read, and the
address is kept only as a hash that changes every day.

| Who | Searches a minute | Searches a day | Live web lookups a day | Streams | Results |
|---|---|---|---|---|---|
| Session (`anon` plan) | 4 | 20 | 2 | 1 | 5 |
| No session | 1 | 3 | 0 | 1 | 3 |
| One address, over all its callers | 60 requests a minute | 200 | | | |

Also: 10 new sessions an hour per address, 20 model calls a day per address that no cache answered (about ten new
searches; after that it gets results without summaries, marked degraded), and one daily model budget per provider shared by everyone, 20% of it
held back from searches. Abuse points per session and address halve every 30 minutes; at 20 a search or a new
session needs a Cloudflare Turnstile token (`X-Turnstile-Token`, answer `challenge_required`), at 40 the plan is
halved (without a bot-check secret, the plan is halved at 20), at 60 and 90 the caller is banned for an hour and a day. Maintenance, read-only, strict limits and no live
web are switches an operator sets from the admin listener. The `/v1` routes answer only our own web origin, take
JSON only (`415` otherwise) and answer no preflight.

## Web page

Needs Node 22. In `.env` set `PUBLIC_BASE_URL=http://localhost:5173` (the API accepts a browser's changes from its
own page only) and start the API as above. Then:

```powershell
cd web
npm ci
npm run dev      # http://localhost:5173
npm test
npm run e2e      # in the installed Microsoft Edge; the API is stubbed
npm run build    # npm run size checks the limit on initial JavaScript
```

## Filling the index

Fetch the search models once with `uv run python -m scripts.models fetch` (they stay in `models/`, out of git;
without them search uses words only). The approved feed and page lists are in `config/seeds`; a new list marked `# DRAFT` on
its first line is refused until someone has read it and removed the mark. Set `FETCH_USER_AGENT` in `.env` to name a
contact URL, then:

```powershell
uv run python -m anveshak.workers.seed --check   # fetch each address once and report
uv run python -m anveshak.workers.seed           # queue them (`--kind page` for the single pages only; repeat monthly)
uv run python -m anveshak.workers.seed --recard  # cards stored while the card model was off or over its limit
uv run arq anveshak.workers.main.WorkerSettings  # work through the queue
uv run python -m anveshak.workers.status         # what is in the index
```

## Admin

The admin listener is a separate process that only accepts a loopback or tailnet address (`ADMIN_BIND`, default
`127.0.0.1`, port 8081) and needs `ADMIN_TOKEN` of at least 32 bytes in `.env`:

```powershell
uv run python -m anveshak.admin serve
uv run anv-admin flags get
uv run anv-admin flags set <flag> false
uv run anv-admin ban <p:uuid | ip:hash> --hours 24 --reason "abuse"
uv run anv-admin unban <subject>
uv run anv-admin events --hours 24
uv run anv-admin tombstone <url> --reason "takedown request"
uv run anv-admin purge
uv run anv-admin trace <run_id>
uv run anv-admin usage --days 7
```

Flags are `read_only`, `disable_live_web`, `disable_trip`, `maintenance` and `strict_limits`; the api sees a change
on its next request. `tombstone` removes a page and keeps it out for good. The purge also runs every hour. Every
action is written to the audit log. `ADMIN_URL` points the client elsewhere.

The attack tests (`uv run python -m evals.d5 run`, offline) write
[the table of what still gets through](evals/reports/d5.md).

## Measuring

The eval sets were checked by a model (`checked_by` on each row); grades are a person's unless marked `by`
(`uv run python -m evals.grade`). A run replays recorded answers;
`--live` states what it will spend and asks before spending it.

```powershell
uv run python -m evals.run b0                            # the baseline: search top five, one summary
uv run python -m evals.run s3 --summaries 20             # our own search beside it (500 cards or more)
uv run python -m evals.grade d1 --pool s3                # grade what both found, without seeing which
uv run python -m evals.scope                             # the gate that decides what can be served
```

## Licence

The code and the evaluation sets are under the [Apache License 2.0](LICENSE); [NOTICE](NOTICE) says what that does
not cover. This is a personal, educational project with no promise of uptime or accuracy. To report a security
problem, see [SECURITY.md](SECURITY.md).
