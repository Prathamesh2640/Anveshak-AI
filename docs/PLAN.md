# Plan: how Anveshak gets built

Requirements live in [`anveshak-docs/`](../anveshak-docs/README.md) and stay normative (`SPEC.md` IDs: FR, NFR,
SEC). What is built in which order is in [`STAGES.md`](STAGES.md). What must be installed or opened first is in
[`PREREQUISITES.md`](PREREQUISITES.md).

## 1. The stage loop

One stage at a time. A stage starts only when the previous one passed its exit gate.

| Step | What happens | Skill or agent |
|---|---|---|
| 1. Plan | Write `docs/plans/stage-N.md`: tasks, files, tests, in test-first order. Owner approves it. | `superpowers:writing-plans` |
| 2. Develop | Failing test first, then the smallest code that passes. Current library docs checked, not remembered. | `superpowers:test-driven-development`, `ponytail`, context7 |
| 3. Test | `pytest`, `ruff`, `mypy` all green. Bugs get a root cause before a fix. | `superpowers:systematic-debugging` |
| 4. Review | Correctness, over-engineering and security reviews of the stage diff. | `/code-review`, `ponytail:ponytail-review`, `security-reviewer`, `/security-review` |
| 5. Suggest | A short report: findings, proposed improvements, what each costs. Owner picks. | stage report |
| 6. Improve and retest | Apply the picked items, rerun everything, run evals where the stage has them. | `superpowers:verification-before-completion`, `eval-runner` |
| 7. Publish | Push, open the PR, update the README progress table. Owner merges. | `stage-gate` |

Used only where relevant: `frontend-design` and Playwright (web UI), `redis-development` (limits, queue, caches),
`mcp-server-dev` (MCP server), `huggingface-skills` (embedder, re-ranker, scanner), `claude-security` (full scan
before the public URL).

The project skill `stage-gate` (`.claude/skills/stage-gate/`) holds the checklist for steps 3 to 7. When a stage
teaches us something, the skill is updated in that same stage. No other custom skill is planned.

## 2. Git rules

- One branch per stage: `stage-N-short-name`. One pull request per stage, merged by the owner.
- Each commit is one meaningful, working change with a conventional message (`feat:`, `fix:`, `test:`, `docs:`,
  `chore:`, `ci:`). Tests pass at every commit. No "wip" or filler commits.
- No AI co-author or attribution lines in commits or pull requests.
- The repository is public. Never commit `.env`, keys, model files, data, or local tooling (`.claude/`, `CLAUDE.md`).
- A commit that finishes a visible piece of work also updates the README progress table.
- Documentation (`docs/` and `anveshak-docs/`) is tracked in this repository and changes in the same commit as
  the behaviour it describes, so the git history shows how the project and its documents grew.
- Nothing unused stays: temporary scripts, dead code and empty folders are removed in the same stage.

## 3. Definition of done for a stage

1. Every listed requirement ID has a test that passes.
2. `ruff`, `mypy`, `pytest` and CI are green.
3. Review findings are fixed or recorded with a reason.
4. The stage exit gate in `STAGES.md` is demonstrated, with the command and its output.
5. README progress and these docs match what was built.

## 4. Development environment (decision, 2026-12-11)

Code stays on the Windows drive and Python runs natively. Postgres and the two Redis instances run in Docker
inside WSL2 `Ubuntu-24.04`, reached over `localhost`; their data stays in Docker volumes inside WSL.

- **Why:** the production host and CI run the same container images, and Windows has no official Redis build.
- **Differs from `SETUP.md` §1.2**, which puts the repository inside WSL. That matters for bind-mounted code;
  this layout mounts none.
- **Revisit** at stage 6: the production host runs the full compose stack on Linux.

## 5. Repository layout

Folders are created by the stage that first needs them.

| Path | Holds | From stage |
|---|---|---|
| `anveshak/{api,core,workers}/` | application package | 1 |
| `anveshak/mcp/` | MCP server | 11 |
| `tests/` | unit, property, integration, contract tests | 1 |
| `migrations/` | Alembic migrations | 1 |
| `infra/` | compose files, Dockerfile, Caddy, Prometheus, scripts | 1 |
| `config/` | YAML configs from SPEC §7.4 | 1 |
| `evals/` | datasets, attacks, runners, reports | 2 |
| `prompts/` | versioned prompts | 2 |
| `models/` | model manifest (files are ignored) | 3 |
| `web/` | React PWA and Pages Functions | 3 |
| `lab/` | optional notebooks and the reference BM25 | 10 |
| `docs/` | this plan, stage plans, runbooks | 0 |
| `scripts/` | local developer commands | 0 |
