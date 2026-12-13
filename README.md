# Anveshak AI (अन्वेषक)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/logo-dark.svg">
    <img src="brand/logo.svg" alt="Anveshak अन्वेषक" width="420">
  </picture>
</p>

Describe what you want in plain words (English, Hindi or Hinglish). Anveshak returns the few best sources,
summarised with verified quotes, or says it could not find a good match. Open web app and API, no login, built to
run on free tiers.

**Status:** the foundation (stage 1) is complete: API, database with per-session isolation, anonymous sessions
and CI. The code for stage 2 (search providers, model gateway, eval runner, and a gate that decides whether a
request can be served) is in place; its numbers are not measured yet. Search works over the API and in a web page.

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

Fetch the search models once with `uv run python -m scripts.models fetch`, read the lists in `config/seeds` and
remove the `# DRAFT` line from those you approve. Then:

```powershell
uv run python -m anveshak.workers.seed --check   # fetch each feed once and report
uv run python -m anveshak.workers.seed           # queue them
uv run arq anveshak.workers.main.WorkerSettings  # work through the queue
uv run python -m anveshak.workers.status         # what is in the index
```
