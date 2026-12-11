# Features built so far

Only what works in the code today. The wider design is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Local development environment

- One command starts Postgres (with pgvector) and two Redis instances: one that never evicts, one LRU cache.
- A check command proves they are reachable and correctly configured.
- Secrets and a session signing key pair are generated locally and never committed or overwritten.
- Database roles follow least privilege: the application role cannot create tables.

## Database

- Alembic migrations, run by a separate owner role.
- Tables for sessions, API keys, plans, runs, feedback, session memory, usage, flags and the audit log.
- Row-level security on every table of per-session data: the application sees only the rows of the session it is
  acting for, and none when it is acting for nobody.
- Deleting a session removes everything it owns.
- The application cannot change plans, bans or flags, or rewrite the audit log.

## API skeleton

- `GET /healthz` reports that the process is up.
- `GET /readyz` checks the database and both Redis instances, with timeouts, and names what failed.
- `GET /metrics` exposes Prometheus request timings by route.
- OpenAPI documentation at `/docs`.

## Request safety and logging

- One error shape for every failure, with a request id.
- Security headers on every response, including a strict content security policy.
- Request bodies over 32 KB are refused.
- JSON logs with tokens, cookies, IP addresses and keys in URLs removed, including lines logged by libraries.
