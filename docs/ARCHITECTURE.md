# Architecture (proposed system)

What Anveshak is designed to be. For what exists today, see [FEATURES.md](FEATURES.md).

## Goal

A person describes a need in English, Hindi or Hinglish and gets the few best sources, summarised with quotes that
were checked against the source, or an honest "not found". Focus: learning and career resources, and "which option
saves me time" decisions, including comparing ways to travel from A to B. Open web app and API, no login, no
recurring cost.

## Shape

A modular monolith with ports and adapters: model providers, stores, search engines and the ML runtime are swapped
by configuration, and scaling means more containers.

```mermaid
flowchart LR
  U[Web app and API clients] --> E[Edge proxy] --> API[FastAPI]
  API --> P[Pipelines: discover, decide, trip, refine]
  P --> R[Retrieval: Postgres full text + pgvector]
  P --> G[LLM gateway with caches]
  P --> S[Guard: sanitise, scan, verify]
  API --> PG[(Postgres)]
  API --> RS[(Redis: limits and queue)]
  API --> RC[(Redis: cache)]
  W[Worker: ingestion and jobs] --> PG
  W --> RS
  A[Admin listener: flags, bans, takedowns, purge] --> PG
  A --> RS
```

## Request path

E-mail addresses, phone numbers, id numbers and decimal coordinates are removed from the text once, on arrival, so
nothing after that ever reads them.

1. Check that the request is something the service can serve. Fixed rules catch empty text, greetings and bare
   links at no cost; a recent verdict is reused; otherwise the smallest model answers with one word. A request that
   cannot be served gets an honest reason and costs no search or summary. A refusal is an answer of its own kind,
   neither an error nor "not found", with a fixed message. If that model cannot answer, the request goes through:
   the check saves cost and is not a security control, and safety checks run separately.
2. Work out the intent and whether the request is safe to serve (a request in crisis, or one to be refused, gets a
   fixed message and no results), and ask a clarifying question if the answer would change the results.
3. Search our own index first. Search the live web only when the index is not good enough, under hard daily caps.
4. Re-rank, then decide: found, partly found, or not found.
5. Summarise. Every claim carries a quote that is matched against the stored source, or the claim is dropped.

The embedding and re-ranking models are files that may be absent: the index is then searched by words only, nothing
is called found, and the answer says it is degraded.

Cards come from blog and podcast feeds. Video is not ingested yet: YouTube's robots.txt forbids its channel feeds,
and no YouTube API is used.

## Rules the design holds to

- The component that reads untrusted web text has no tools, secrets, memory or network access.
- No state is kept inside a process between requests. Every external call has a timeout, every cache key expires.
- Coordinates are never stored or logged. The service never fetches a URL supplied by a user.
- Anonymous sessions with signed tokens, per-session data isolation in the database, rate limits on every route.
- Every release is measured against a simple baseline: web search top five plus an LLM summary.

## Security, limits and content safety as built

Where the code differs from the design above.

- **One scanner, made of patterns.** Text that carries instructions for a model is found by regular expressions over
  normalised text (`config/guard.yaml`). There is no classifier model; one is planned for a later stage. A page the
  scanner flags is stored marked and never returned, and a host with three such pages in a week is hidden until they
  age out. The offline attack table below says what that leaves open.
- **The admin listener is a separate process.** It binds only to loopback or the tailnet range, needs a token of at
  least 32 bytes and is the only process that holds the maintenance database password. The api's settings know
  neither. It switches the kill switches, bans, takes pages down and runs the purge.
- **The purge runs in the admin process, not the worker.** The worker reads hostile pages and must hold no such
  password. The purge runs every hour and on request, under a Redis lock, in batches of 1,000 rows.
- **Plans and switches reach the api through a mirror.** The api reads them from Postgres into one Redis key that
  expires after ten seconds; the admin listener deletes the key on a change, so a switch is seen by the next
  request and never later than ten seconds.
- **The caller's address is the socket's, or the one our proxy names under its secret.** `X-Forwarded-For` and similar
  headers are not read, because anyone can write them. `X-Client-IP` is read only when the request also carries the
  origin secret, which the proxy sets after deleting whatever the caller sent. An address is kept only as a keyed hash
  that changes every day.
- **Limits fail closed.** Counters are Lua scripts in the Redis that never evicts; when it cannot be read, the
  request is refused with 503. A search that the crisis rule catches is answered before any limit, ban or
  bot-check, under a limit of its own.
- **One daily model budget** per provider is shared by everyone: a call reserves its most before it is made and
  settles what it used, and a fifth of the allowance is never given to searches. With the budget spent, searches
  answer from the index without summaries.

### Worst-case attack table

`python -m evals.d5 run` plays 300 attacks offline against a stand-in model that obeys every instruction it reads
and counts how many still reach a person after each layer: none, sanitise, scan, output check, quote check. At the
last layer 128 of 300 succeed, all of them plain words that no pattern knows; no link, image or prompt marker gets
through. The table by category is in [evals/reports/d5.md](../evals/reports/d5.md). CI fails if an attack that the
committed report records as stopped now gets through. A real model's column is not measured.

## Free-tier budget

The service runs on free tiers only, so capacity is a daily and monthly allowance, not a bill. The scarcest
resource is language-model tokens per day, then live web searches per month. Every request takes the cheapest path
that works: fixed rules, then caches, then the service's own index, and only then the live web and a model, each
under hard daily caps. When an allowance runs out the service is designed to degrade instead of spending: summaries
pause and result cards still show, then only the own index is searched, then requests are asked to retry later.

Tests use fakes and evaluations replay recorded answers, so neither spends allowance. A live evaluation states its
planned spend first, needs confirmation, and is capped to a share of the day. Model choices and limits live in configuration
files, so replacing a model or updating a limit is a one-line change.

## Stack

Python 3.12, FastAPI, Pydantic, Postgres with pgvector, Redis, ONNX Runtime, React, Docker Compose.

Planned and not built: LangGraph for multi-step pipelines and FastMCP for an MCP server. The app uses no agent
framework today; its search pipeline is plain Python.
