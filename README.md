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

**Status:** not deployed yet. Built and tested: anonymous sessions, search with quoted summaries over our own
index, the web page, and the content-safety layers. Still to come: rate limits and abuse protection, the remaining
modes and the public deployment. No feed has been ingested and no quality number has been measured against the
baseline yet.

- [Features built so far](docs/FEATURES.md)
- [Architecture of the proposed system](docs/ARCHITECTURE.md)

## Quick start

Windows with WSL2 (`Ubuntu-24.04` with Docker) and [uv](https://docs.astral.sh/uv/):

```powershell
.\scripts\dev.ps1 up
.\scripts\dev.ps1 migrate
.\scripts\dev.ps1 check
uv run uvicorn anveshak.api.main:app
uv run pytest
```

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
without them search uses words only). The approved feed lists are in `config/seeds`; a new list marked `# DRAFT` on
its first line is refused until someone has read it and removed the mark. Set `FETCH_USER_AGENT` in `.env` to name a
contact URL, then:

```powershell
uv run python -m anveshak.workers.seed --check   # fetch each feed once and report
uv run python -m anveshak.workers.seed           # queue them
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
```

Every action is written to the audit log. `ADMIN_URL` points the client elsewhere.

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

The code is under the [Apache License 2.0](LICENSE).
