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

Python 3.12, FastAPI, Pydantic, Postgres with pgvector, Redis, ONNX Runtime, LangGraph, FastMCP, React,
Docker Compose.
