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

1. Work out the intent, and ask a clarifying question if the answer would change the results.
2. Search our own index first. Search the live web only when the index is not good enough, under hard daily caps.
3. Re-rank, then decide: found, partly found, or not found.
4. Summarise. Every claim carries a quote that is matched against the stored source, or the claim is dropped.

## Rules the design holds to

- The component that reads untrusted web text has no tools, secrets, memory or network access.
- No state is kept inside a process between requests. Every external call has a timeout, every cache key expires.
- Coordinates are never stored or logged. The service never fetches a URL supplied by a user.
- Anonymous sessions with signed tokens, per-session data isolation in the database, rate limits on every route.
- Every release is measured against a simple baseline: web search top five plus an LLM summary.

## Stack

Python 3.12, FastAPI, Pydantic, Postgres with pgvector, Redis, ONNX Runtime, LangGraph, FastMCP, React,
Docker Compose.
