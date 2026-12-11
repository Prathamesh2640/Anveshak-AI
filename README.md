# Anveshak AI (अन्वेषक)

Describe what you want in plain words (English, Hindi or Hinglish). Anveshak returns the few best sources,
summarised with verified quotes, or says it could not find a good match. Open web app and API, no login, built to
run on free tiers.

## Progress

| Stage | What | Status |
|---|---|---|
| 0 | Plan, stages, development environment | done |
| 1 | Foundation: API, database, sessions, CI | not started |
| 2 | Baseline and eval seed | not started |
| 3 | MVP search | not started |
| 4 | Security and limits | not started |
| 5 | Gateway, dashboards, alerts | not started |
| 6 | Public deployment | not started |
| 7–12 | Tier 2 features, ML, load tests | not started |

## Documents

| Read | For |
|---|---|
| [`docs/PLAN.md`](docs/PLAN.md) | how it is built: stage loop, git rules, definition of done |
| [`docs/STAGES.md`](docs/STAGES.md) | what is built in each stage, with exit gates |
| [`docs/PREREQUISITES.md`](docs/PREREQUISITES.md) | tools, accounts, local commands |
| [`anveshak-docs/`](anveshak-docs/README.md) | requirements: brief, architecture, specification, setup guide, design review |

## Quick start

Windows with WSL2 (`Ubuntu-24.04` with Docker) and [uv](https://docs.astral.sh/uv/):

```powershell
.\scripts\dev.ps1 up
.\scripts\dev.ps1 check
```
