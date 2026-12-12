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
request can be served) is in place; its numbers are not measured yet. The API has no search endpoint yet.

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
