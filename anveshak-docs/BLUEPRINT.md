# ANVESHAK (अन्वेषक) — Blueprint

Architecture and how each part is built. Companions: `BRIEF.md` (plan), `SPEC.md` (requirements, API, data), `SETUP.md` (steps), `REVIEW.md` (design review).

## 1. Principles
1. **Solve the problem, measure it.** Every release is compared with baseline **B0** (search API top-5 + LLM summary) and the previous release.
2. **Index-first.** Free tiers allow only tens of live web searches a day; answers come from a seeded, continuously extended index. Live web is a capped fallback.
3. **Safe by construction.** The component that reads untrusted text has no tools, secrets or network; the app has no state-changing external tools; nothing is unlimited.
4. **Stateless and ports-and-adapters.** Providers, stores, search engines, ML runtime are swappable by config; scale = more containers.
5. **Ship less, finish it.** One change per release, each with a number.

## 2. Concept coverage (the eight areas of the AI-engineer roadmap)
| Area | Concepts | Where they live |
|---|---|---|
| **Backend** | REST, auth (signed session JWT + API keys; OAuth = Accounts module), Postgres, indexes, Redis caching, queues, rate limiting, retries/timeouts, SSE, Docker + CI/CD | §3.3, §4.11, §4.14, SPEC §5–6, SETUP |
| **LLM basics** | tokens, attention, context window, temperature, KV cache, prompting, structured output, fine-tuning, MoE, RLHF | token/context budgeter and per-node temperature and constrained JSON (§4.1); attention/KV-cache/MoE/DPO as small explainer notebooks in `lab/` (optional); fine-tuning as optional Tier 3 |
| **RAG** | embeddings, chunking, vector DB, cosine, HNSW, hybrid search, reranking, query rewriting, metadata filters, citations | §4.3–4.5 |
| **Agents** | tool calling, agent loop (ReAct), planning, short/long memory, MCP, multi-agent (evaluated and rejected, ADR-05), human-in-the-loop, error recovery, stop conditions | §4.2 (clarify interrupt), §4.7 (Refine agent + MCP) |
| **Evals** | golden dataset, LLM judge, faithfulness, relevance, hallucination checks, pairwise, regression, CI, tracing (`anv-admin trace`), A/B (replaced by offline replay + staged flags: traffic too small) | §4.13 |
| **AI system design** | routing, semantic cache, prompt cache, streaming, fallback models, token budgets, rate limits, batch vs real-time, TTFT, cost/request | §3.5, §4.1, §4.11 |
| **AI security** | prompt injection, indirect injection, jailbreaks, guardrails, output validation, PII redaction, leakage, least privilege, sandboxing, red teaming | §4.9–4.10 |
| **Deployment** | API vs self-host, vLLM, quantisation, continuous batching, GPU memory, autoscaling, cold starts, versioning, monitoring, canary | §3.6, §6; vLLM/quantisation/batching as an optional measured lab (§4.16) |

## 3. Architecture

### 3.1 Components — a modular monolith
```mermaid
flowchart LR
  U[Browser SPA on Cloudflare Pages] -->|same-origin /v1 /mcp| PF[Pages Function proxy: origin secret, streams SSE]
  C[API or MCP client] --> PF
  PF --> FN[Tailscale Funnel]
  FN --> CD[Caddy: 403 without origin secret]
  CD --> API[api replicas: FastAPI]
  API --> ORCH[Pipelines: discover, decide, trip, refine]
  ORCH --> GW[LLM gateway + caches + single-flight]
  ORCH --> RET[Retrieval: Postgres FTS + pgvector]
  ORCH --> RR[Re-ranker + calibrator]
  ORCH --> GD[Guard: sanitise, scan, verify, safety]
  ORCH --> GEO[Geo adapters]
  API --> PG[(Postgres + pgvector)]
  API --> RS[(redis-state: limits, bans, denylist, queue)]
  API --> RC[(redis-cache: responses, geo, pages)]
  WK[worker: ingest, embed, retention, rollups, forecast, evals] --> PG
  WK --> RS
  API -.ML_MODE=remote.-> ML[ml service: ONNX embed, rerank, scan]
  GW --> P[Free LLM providers] 
  GW -.degrade.-> LOC[Local small model]
  ADM[admin app :8081, tailnet only] --> PG
  API --> OBS[Prometheus, Grafana, Alertmanager]
```
Default: ONNX models in-process. At L1 a single shared `ml` service avoids loading the models once per replica.

### 3.2 Code structure
```
anveshak/
  api/        routes, SSE, middleware (session, limits, request id), admin app
  core/       graph/ (pipelines) · gateway/ · retrieval/ · rerank/ · intent/ · cards/ · guard/ · geo/ · tenancy/ · ml/ · sqlagent/ (admin) · common/
  workers/    arq jobs
  mcp/        MCP server + in-process client
```
Ports (interfaces with swappable adapters): `LLMProvider`, `SearchAdapter`, `VectorStore`, `Embedder`, `Reranker`, `Cache`, `Queue`, `Geocoder`, `RoutingEngine`. Business logic imports ports only; tests inject fakes.

### 3.3 Identity, sessions, saved data (no login)
| Aspect | Design |
|---|---|
| Session | First request without a valid token creates `sid` and a **signed JWT** (EdDSA; `sid, iat, exp`). Web: `anv_s` cookie (HttpOnly, Secure, SameSite=Lax) via the Pages proxy. API: `POST /v1/sessions` returns a token for `X-Session-Token`. |
| Expiry | 30-day sliding (re-issue after 24 h), 90-day cap; revocation via the non-evicting `redis-state` denylist. |
| Keys | `POST /v1/keys` (bot-check): `anv_live_…`, SHA-256 stored, shown once; principal = key; ≤ 2 per session; revocable by owner or admin. |
| Stored per principal | runs/results (30 d), feedback, stars, session memory (level, formats, language), share links (30 d). |
| Stateless calls | No token → results cached 24 h by request hash; nothing attached to anyone. |
| Isolation | Every principal-owned table has `principal_id`; **RLS** on `app.principal` per transaction. |
| Export / delete | `GET /v1/sessions/export`; `DELETE /v1/sessions/me` hard-deletes and denylists. |
| Phase 2 | `POST /v1/accounts/claim` merges a session into a `users` row (nullable `user_id` exists). |

### 3.4 Index-first retrieval and request journeys
- **Own index first:** cards from feeds (blogs, YouTube channel RSS, podcast RSS), HN/arXiv adapters. Query = Postgres FTS ∪ pgvector, fused by RRF.
- **Live web only if** top calibrated relevance < threshold **and** `LIVE_WEB_DAILY_CAP` and the principal's live cap allow; ≤ 2 adapters per search (Exa for descriptive queries, Tavily as alternate). Fetched pages become cards; only URLs we fetched ourselves are persisted (never provider snippets).
- **NOT_FOUND** stores the scrubbed topic in `index_requests`; nightly ingestion prioritises frequent missing topics.
- **Journeys:** *Discover* (session → cache/single-flight → intent → clarify gate → retrieval → re-rank → sufficiency → summaries → verify → stream); *Decide* (same, `DecisionBrief`); *Trip* (resolve places → routes ∥ sourced guidance → rule verdict → map links); *Refine* (follow-up over the current run's cards via the agent).

### 3.5 Pipeline stages and latency budgets (targets)
| # | Stage | p50 / p95 | On failure |
|---|---|---|---|
| 0 | Edge + proxy | 30 / 80 ms | 429 / bot-check |
| 1 | Principal + limits | 3 / 10 ms | stateless or `session_expired` |
| 2 | Cache + single-flight | 20 / 60 ms | miss |
| 3 | Intent (+ safety/scope) | 500 / 1,200 ms | rule fallback |
| 4 | Clarify gate | 20 / 60 ms | proceed with assumptions |
| 5 | Retrieval (own index; live only if allowed) | 120 ms; live deadline 1,500 ms | index-only |
| 6 | Fetch + extract (live results only, ≤ 6 URLs) | deadline 2,500 ms | metadata-only card |
| 7 | Sanitise + scan | 30 / 100 ms | drop chunk |
| 8 | Cards (batched, only for new docs) | 400 / 1,000 ms | metadata-only |
| 9 | Re-rank + calibrate | 150 / 350 ms | RRF order |
| 10 | Sufficiency | 5 ms | PARTIAL |
| 11 | Summaries / brief | stream 4–8 s | cards only |
| 12 | Verify + output filter | 30 ms | drop claim |
| T | Trip path | 1.5 / 4 s | map links + sourced guidance |
Cards stream as soon as stage 9 finishes (≈ 2–3 s); never wait for summaries.

### 3.6 Scale ladder
| Level | Trigger (dashboards) | Change |
|---|---|---|
| **L0** | default | `docker compose up -d` (api, worker, postgres, redis-state, redis-cache, caddy) |
| **L1** | first-card p95 > 5 s, CPU > 70% for 15 min, or queue lag > 60 s | `ML_MODE=remote`, `docker compose --profile ml up -d`, `docker compose up -d --scale api=3 --scale worker=2` (Caddy discovers replicas within ~5 s) |
| **L2** | single host saturated | run `worker` and `ml` on a second machine against the same Postgres/Redis over Tailscale (documented, not built) |
| **L3** | HA / more traffic | managed Postgres + Redis via env URLs, containers on a platform, CDN in front (documented) |
Admission control at every level: per-principal limits, concurrency caps, `503 + Retry-After` beyond a CPU-queue threshold, circuit breakers, budget governor, single-flight.

### 3.7 Cloud mapping (portability)
| Component | AWS | Azure | GCP |
|---|---|---|---|
| Containers | ECS Fargate / App Runner | Container Apps | Cloud Run |
| Postgres + pgvector | RDS/Aurora | Azure Database for PostgreSQL | Cloud SQL |
| Redis | ElastiCache | Azure Cache for Redis | Memorystore |
| Queue (managed variant) | SQS | Service Bus | Pub/Sub |
| Secrets / metrics | Secrets Manager / CloudWatch | Key Vault / Monitor | Secret Manager / Monitoring |

### 3.8 Resource budget (single host, 8–12 GB)
Postgres 2.0 · api (2 workers, in-process models) 2.5 · worker 1.0 · Redis ×2 0.6 · Prometheus + Grafana + Alertmanager + exporters 1.0 · Caddy 0.1 · OS/headroom 1.5 → ≈ 8.7 GB. Optional local degrade model +2.0 GB.

## 4. Components — what, how, measure

### 4.1 LLM gateway and router (LLM basics, system design)
- All LLM calls go through one library: **T1** small/fast, **T2** strongest free, **T3** local degrade; model ids in `router.yaml`.
- **Policy:** hard filters (circuit closed, fits window, JSON-capable, quota left) → node default tier (intent T1, cards T1 batched, summary T1, decide/trip guidance T2) → **cascade**: cheap verifiers (schema valid, quote-verify rate, language) → escalate once to T2 → fallback provider on error/429.
- **Efficiency:** L1 exact cache, L2 semantic cache (cosine ≥ 0.93 and same filters/assumptions), page cache, **single-flight** (identical in-flight requests share one run), static prompt prefix first (provider prefix cache), per-stage token budgets, deterministic truncation, temperature 0 for JSON/intent and ≈ 0.2 for summaries, grammar/JSON-schema constrained output with one repair retry.
- **Ledger:** `llm_calls` (tokens, latency, tier, cache, shadow cost) feeds dashboards and the budget governor. Hedged requests and speculative web calls are **not** used (they burn scarce quota).
- **Measure:** shadow $/1K searches, p95, cache hit and wrong-hit rates, escalation rate, quality at fixed cost (always-T1 vs always-T2 vs cascade on the eval set).

### 4.2 Intent and clarification (agents: human-in-the-loop)
- One structured call → `Intent` (task, topic, goal, level, formats, freshness, language, constraints, ambiguity, assumptions, scope/safety class). Language by script ratio (Devanagari vs Latin) plus the LLM.
- **Gate:** ask only if running the top-2 interpretations on the own index gives low overlap (`D = 1 − Jaccard@10 ≥ 0.5`) and the missing slot is level/goal/format and not in session memory. Max 1 round, 2 tap questions, always **Skip**. A logistic classifier (M1) replaces the rule only when ≥ 200 labelled cases exist and it beats the rule on F1.
- Reasoning stays a hidden structured scratchpad; only structured fields are stored.
- **Measure:** ask-rate ≤ 25%, avg questions/session ≤ 0.3, nDCG gain when asked, skip rate.

### 4.3 Ingestion, extraction, cards (RAG, data pipelines)
- Sources: feeds and sitemaps you seed (blogs, YouTube channel RSS, podcast RSS, Podcast Index), HN, arXiv, plus capped live results.
- Pipeline (queue, idempotent): canonicalise URL → dedup (URL hash, simhash) → SSRF-safe fetch → extract (trafilatura / PyMuPDF for feed PDFs only) → sanitise + scan → chunk (≈ 256 tokens, 12% overlap, headings first; transcripts in 60–90 s windows) → **card** (LLM, batched ×5, from title/meta/headings/first ~1,200 tokens) → embed → upsert.
- **Card** = title, gist (≤ 40 words), level, topics, duration, language, **evidence basis** (`full_text|transcript|show_notes|metadata_only`) — the indexed unit for descriptive queries.
- Retention: chunks 30 d; **video-API-derived cards ≤ 30 d** (provider rule); never store provider snippets.
- Data-quality checks after each batch (completeness, uniqueness, embedding dim/norm, freshness, language coverage, extraction failures, evidence integrity, per-domain injection rate).
- **Measure:** docs/min per stage, card cost per doc, failure rate, dedup precision.

### 4.4 Retrieval, re-ranking, calibration (RAG)
- **Embeddings:** multilingual small encoder (ONNX int8, CPU); bake-off on our eval set (nDCG@10 vs ms/query). Query prefix `query:`, card prefix `passage:`; L2-normalised (cosine = inner product).
- **Index:** pgvector HNSW (`m=16`, `ef_construction=64`; sweep `ef_search`), `halfvec(384)`; iterative scans or per-type partitions so filters don't under-return.
- **Lexical:** Postgres FTS (`websearch_to_tsquery`, `ts_rank_cd`). A from-scratch BM25 (`k1=1.2, b=0.75`) lives in `lab/` as a validated reference and benchmark; it is **not** in the serving path (per-replica memory, staleness).
- **Fusion:** RRF `Σ 1/(60 + rank)` over FTS, vector and (if allowed) live lists; MMR/per-domain cap for diversity; SQL pre-filters (type, language, date, duration, level).
- **Query planning:** rule-based sub-queries (≤ 3); HyDE and extra rewrites are off unless an ablation shows gain.
- **Re-rank:** cross-encoder over (query + intent hints, card), `max_len 256`, batch 32, ONNX int8; **isotonic calibration (M3)** → P(relevant); ties broken by freshness/level fit.
- **Measure:** nDCG@10, Recall@50, MRR; lift of each stage (FTS only, vector only, hybrid, + re-rank); ECE; re-rank p95.

### 4.5 Abstention and grounded generation (hallucination control)
- **Sufficiency:** `p_max < T_low` → NOT_FOUND; fewer than `k` items ≥ `T_mid` when several are needed → PARTIAL; else FOUND. Thresholds tuned on D3 with false-answer cost = 3× false-abstain.
- **Summaries:** per source 3–5 bullets, each `{text, evidence:{chunk_id, quote ≤ 25 words}}` in constrained JSON; reading order and "what's missing" from structured bullets only. `why_matched` is templated from structured fields.
- **Quote verification:** each quote must fuzzy-match (≥ 0.9) a stored chunk or the bullet is dropped; < 2 verified bullets → metadata-only card.
- **Output filter:** only retrieved URLs; HTML stripped; no remote images; schema-validated.
- **Measure:** false-answer rate, over-abstention, citation precision, fabricated-citation rate.

### 4.6 Decide, Trip Compare, Simplify
- **Decide:** `DecisionBrief` {options (pros, cons, when-to-choose, evidence), decision rules, `what_i_cannot_know`}; any number must come from a verified quote.
- **Trip Compare:** places typed, or "Use my location" (tap only; explainer line; denied/timeout → typing, never a dead end; coordinates only in the POST body, rounded to ~100 m, never stored/logged).
  1. Geocode (`Geocoder` port: openrouteservice first, public Nominatim fallback ≤ 1 req/s app-wide, cached 30 d; ≤ 3 candidates; ambiguous → tap chips).
  2. Route (`RoutingEngine` port: openrouteservice) for drive, cycle, walk in parallel; cache distance/duration 24 h; **no route geometry stored**; labelled "typical, no live traffic".
  3. Sourced guidance for trains/metro/bus through the normal pipeline (citations).
  4. **Rule verdict** (R1 walk ≤ 1.5 km competitive; R2 fastest computed; R5 sourced congestion/rail caveat; R6 least-effort prefers sourced transit; R7 degraded → guidance only). The LLM may phrase it but may not add numbers (validator).
  5. Map links (Google Maps / OpenStreetMap) with origin/destination prefilled for live transit.
  Quota exhausted or `disable_trip` → guidance + links + banner. Attribution string shown as required by the provider.
- **Simplify:** re-run only the summary step at beginner level; cached per card+level.

### 4.7 Refine agent and MCP (agents)
- **Refine:** follow-ups over the *current result set* ("which suits a beginner?", "shortest?", "compare 1 and 3"). A bounded ReAct loop (max 3 steps, token/time caps, repeated-action stop) using three read-only tools: `get_card`, `compare_cards`, `search_more` (counts against the live cap). Answers are grounded in card evidence or refused.
- **MCP server** at `/mcp` (FastMCP, streamable HTTP): tools `discover`, `compare_options`, `trip_compare`; same principal limits as REST (optional bearer key). Tool descriptions hashed at startup; outputs treated as untrusted data; no URL-fetching tool.
- The agent calls its tools through an **in-process MCP client** so the protocol is exercised without extra processes.
- Short-term memory = run state in Postgres; long-term = `session_memory` (level, formats, language), visible and deletable.
- **Measure:** tool-selection accuracy (30 prompts), task success, steps/task, refusals when evidence is missing.

### 4.8 Admin metrics Q&A (guarded Text-to-SQL, CLI only)
`anv-admin ask "…"` over the `pub` aggregate views only (quality, latency, usage, abstention, quota). Pipeline: schema linking → generate (T2, JSON) → `sqlglot` AST guard (single `SELECT`/`WITH`, allow-listed relations/columns, deny dangerous functions incl. `set_config`, no comments, enforced `LIMIT`) → `EXPLAIN` cost gate → read-only transaction as `anv_pub_ro` (`statement_timeout 2 s`) → answer with the SQL shown; ≤ 2 repairs. **Not exposed publicly.** Measure: execution accuracy and adversarial block rate on D6 (40 + 20).

### 4.9 Security architecture
**Threats:** direct/indirect injection, jailbreak, exfiltration via links/images, SSRF, index poisoning/SEO, cost/DoS on an open API, PII leakage, supply chain.
**Core split:** the *quarantined reader* (cards, summaries, decide/trip guidance) sees untrusted text but has **no tools, secrets, memory or network** and returns schema-validated JSON; the *orchestrator* sees only typed fields.
**Layers:** (1) edge limits + bot-check; (2) sanitise (visible text only; strip hidden CSS, comments, zero-width/tag characters; length caps); (3) delimited "data, not instructions" prompts; (4) regex pre-filter + injection classifier (M5) per chunk, flagged chunks dropped; (5) constrained outputs; (6) quote verification; (7) output filter (retrieved-URL allow-list, no images/HTML); (8) canary token in prompts; (9) PII/coordinate scrubbing before logs and third-party calls; (10) SSRF-safe fetcher (IP-pinned, private ranges blocked, redirect/size/time caps, robots.txt, no JS); (11) per-service secrets, non-root read-only containers, least-privilege DB roles; (12) pinned dependencies, `gitleaks`, `pip-audit`, Trivy.
**Red team:** ≥ 300 injected pages from a local fixture site (override, role-play, hidden text, encodings, multilingual, exfil-via-link, fake system messages, SEO ranking manipulation, poisoned transcripts, hostile place names); record attack-success rate before/after each layer.

### 4.10 Content safety and legal controls
- **Safety classes** from the intent step: `refuse` (weapons/explosives instructions, CSAM-related, targeted harassment/doxxing), `crisis` (self-harm → supportive message + configurable verified helpline resources, no result list), `caution` (medical, legal, financial → results with a caution banner), `ok`.
- Blocked prompts are counted by the abuse rules and logged scrubbed.
- **Legal checklist:** YouTube-API-derived data ≤ 30 days and the required notices on the Privacy page; provider attribution strings; no persisted provider snippets; robots.txt respected; quotes ≤ 25 words with link-out; `/takedown` page and `anv-admin tombstone <url>`; terms and fair-use page.

### 4.11 Multi-user management and abuse control
- **Principals:** web session, keyless API (per IP-hash), keyed. **Plans:** `anon`, `keyed` (limits in `plans`; per-principal overrides in `limit_overrides`); ban = `banned_until`.
- **Mechanics:** Redis token buckets (atomic Lua) per principal and per IP-hash; per-principal concurrency counter; global daily LLM pool with reservation/refund, `LIVE_WEB_DAILY_CAP`, `TRIP_DAILY_CAP`; interactive requests take priority over batch jobs.
- **Abuse rules:** points for bursts over limit, blocked/unsafe prompts, injection hits, bot-check failures, identical floods; decay with a 30-min half-life; thresholds → bot-check → throttle → temporary ban → admin review; all in `abuse_events`.
- **Admin:** `anv-admin` (find, ban/unban, set-plan, revoke-key, usage, events, flags, tombstone, trace, ask) on the tailnet-only admin app; audit log for every action.
- **Kill switches:** `read_only`, `disable_live_web`, `disable_trip`, `maintenance`, `strict_limits`.
- **Metering:** Redis counters → hourly rollup into `usage_daily`; `GET /v1/usage` shows the caller's remaining limits. Hot path writes nothing to Postgres except the batched run record.

### 4.12 ML models, forecasting, artifacts (classification, forecasting, NLP, lifecycle)
| ID | Model | Type | Promote only if | Fallback |
|---|---|---|---|---|
| M3 | Relevance calibrator | isotonic regression on re-rank scores | ECE ≤ 0.05 on held-out | fixed sigmoid |
| M5 | Injection scanner | pretrained classifier, threshold-tuned on D5 | recall ≥ 95% at FPR ≤ 2% | regex only |
| M1 | Clarify gate (optional) | logistic/GBDT on gate features | F1 ≥ rule + 5 pts, ask-rate ≤ 25% (≥ 200 labels) | rule |
| M7 | Usage forecaster | ETS (weekly seasonality) vs seasonal-naive, rolling-origin backtest | sMAPE ≤ baseline | last-week average |
| M9/M10 | Embedder, cross-encoder | bake-off on D1 under CPU budget | nDCG@10 gain at latency budget | current |
- **Forecast use:** hourly admission targets for the budget governor; alert when P(quota exhausted before reset) > 0.5; Trust-page chart.
- **Artifacts:** model files in `models/` with SHA-256 in `model_registry` (`candidate|prod|retired`), a model card per version (data, metrics, slice metrics by language, limits, rollback); loader refuses unregistered/modified files. Promotion = eval gate passes; rollback = flip status.
- **Drift:** weekly PSI on three signals (query length, top-1 relevance, abstain rate) vs baseline; alert > 0.2.
- **Run manifest** (model ids, prompt versions, index version, git sha) stored with every answer.

### 4.13 Evals and the improvement loop
- **Datasets** (small, versioned in git, with dataset cards): D1 retrieval (100 human-graded + 200 synthetic descriptive queries incl. Hinglish slice), D2 clarify (120), D3 answerable/unanswerable (60 + 60), D4 faithfulness (30 sources), D5 security (≥ 300), D6 admin SQL (40 + 20 adversarial), D7 end-to-end tasks (30), D9 decide/trip (30), D10 abuse simulation (10 scenarios).
- **Metrics:** nDCG@10, Recall@50, MRR; false-answer, over-abstain, ECE; faithfulness, citation precision; ask-rate/gain; attack success rate; p50/p95; shadow cost per search; trip numeric-grounding violations (must be 0).
- **Judge discipline:** fixed rubric, pairwise with position swap, calibrated on ≥ 100 human labels (Cohen's κ ≥ 0.6), cached by hash.
- **CI:** PR = unit + property + contract + **eval-lite on recorded fixtures**; `main` = live **eval-smoke** (~60 cases) before publish; nightly full eval on the host. Merge/publish blocked on regression (`evals/gates.yaml`).
- **Loop (weekly):** instrument → `make weekly-report` (failure clusters, metrics vs last week and B0, quota forecast, drift, adoption) → label top failures (retrieval miss, rank error, grounding fail, wrong abstain, needless clarify, injection, geo error, latency, provider error) → fix one thing → verify (CI + offline replay of logged queries) → staged flag rollout (5% → 25% → 100%, auto-rollback on guardrail breach) → add regression case + changelog line with metric deltas.
- **Feedback flywheel:** 👍/👎/"not what I meant" → `eval_candidates` → `anv review` → accepted items join D1/D3/D7.
- **Tracing without a tracing stack:** every run stores `stage_ms`, `manifest`, and linked `llm_calls`; `anv-admin trace <run_id>` prints the timeline.

### 4.14 Backend standards (scale-ready code)
FastAPI `/v1` with OpenAPI as contract; Pydantic v2; uniform error envelope; idempotency keys; Alembic migrations (expand → backfill → contract); RLS on principal tables; **two Redis instances** (`redis-state` noeviction + AOF for limits/bans/denylist/queue; `redis-cache` LRU for caches, every key has a TTL); arq workers with idempotent jobs, retries with jitter, dead-letter; SSE with heartbeats and no proxy buffering; deadlines and timeouts on every external call; config from environment only; no process-level shared state.
**PR gate:** no cross-request in-process state · timeouts/retries on all external calls · TTL on cache keys · indexed predicates · idempotent jobs · rate-limit class + OpenAPI schema on endpoints · LLM calls only via the gateway · metric added · failure path tested.

### 4.15 Ease layer (kept small)
Deep links `/?q=…`; share with WhatsApp/Web Share and an Open-Graph preview page (`noindex`); templates gallery (10 starters); English/Hindi UI; installable PWA (precache shell, network-only for `/v1/*`); `/docs` Swagger + copy-as-curl snippets. Adoption metrics (activation, D7 return, share rate, API keys with ≥ 10 calls, time-to-first-result) go to the weekly report.

### 4.16 Serving lab (optional, Tier 3)
Reproducible Kaggle-GPU notebook comparing vLLM, llama.cpp (CPU) and plain `generate` across concurrency 1/4/16/32 and FP16 vs int4: tokens/s, TTFT p50/p95, memory (weights vs KV), quality delta on D4/D7 subsets, $/1K requests from a reference price. Production serving stays on free APIs with a local degrade model.

## 5. Data management
### 5.1 Data classes and retention
| Class | Store | Retention | Deletion |
|---|---|---|---|
| Cards, embeddings (public derived) | Postgres | by type; **video ≤ 30 d**; news 1 d; evergreen 30 d | tombstone |
| Evidence chunks | Postgres | 30 d | auto |
| Principal data (runs, results, feedback, stars, memory) | Postgres + RLS | 30 d sliding, 90 d cap | user delete / expiry |
| Share links | Postgres | 30 d | revoke/expire |
| Geo caches (geocode 30 d, route numbers 24 h) | Redis cache | TTL | auto; no principal |
| Location | not stored | request only | — |
| Telemetry, abuse events | Postgres | 90 d raw; daily aggregates kept | purge job |
| Keys | hash + prefix | until revoked (+30 d) | revoke |
| Registry, evals | Postgres + git | permanent | — |
### 5.2 Lifecycle
Blue/green index versions (new embedder = new column + backfill + shadow eval + cutover); weekly link-rot check; Alembic expand/contract; nightly encrypted `pg_dump` off-box (private key **not** on the host), monthly restore drill (RPO ≤ 24 h, RTO ≤ 2 h); retention jobs run as `anv_maint`.
### 5.3 Capacity
`max_searches_per_day = R / ((1 − h) × C)` with R measured free-LLM requests/day, h cache-hit rate, C ≈ 2–3 calls per index-first search. Example: R = 2,000, h = 0.4, C = 3 → ≈ 1,100 searches/day ≈ 50–100 daily users. Trips: `min(R_dir/3, R_geo/2)/(1 − h_geo)`, capped by `TRIP_DAILY_CAP`. Degrade ladder: cache → index-only → metadata-only cards → "busy, retry in N s".

## 6. Deployment
### 6.1 Topology (default: one always-on host you control)
Cloudflare Pages (SPA + Functions proxy: adds `X-Origin-Auth` and `X-Client-IP`, streams SSE, keeps cookies first-party) → Tailscale Funnel → Caddy (403 without secret) → api. Admin (:8081) and Grafana only through `tailscale serve` (tailnet-only). Images from GitHub Actions → GHCR; the host pulls the `prod` tag every 5 minutes. Profiles: **L** local, **H** home host (public), optional **C** container platform.
### 6.2 External services — record measured limits in `quotas.yaml`
Groq, Gemini, Workers AI, OpenRouter (LLM) · Tavily, Exa (live web; credits are the binding limit) · YouTube Data API (quota; 30-day storage rule) · Podcast Index · openrouteservice (per-endpoint limits; exact attribution; configurable base URL; no geometry storage) · Nominatim (1 req/s, User-Agent, cache, no autocomplete) · Turnstile · Cloudflare Pages Functions (100k requests/day; 10 ms CPU; streaming allowed).
### 6.3 Kill switches
`read_only` · `disable_live_web` · `disable_trip` · `maintenance` · `strict_limits` (halves all limits). Each has a runbook line and a monthly test.
### 6.4 Release and rollback
Images tagged `sha-<git>`; promote by moving `prod`; rollback = promote an older sha (≤ 7 min); migrations expand/contract so the previous image runs on the new schema; behavioural changes ship behind flags and registry status.

## 7. Roadmap (exit criteria)
| Sprint | Build | Exit |
|---|---|---|
| S0 | Repo, compose, sessions, CI stub | session cookie; `/docs`; CI green |
| S1 | Adapters + B0 + eval seed | B0 numbers committed |
| S2 | Index → retrieval → re-rank → abstain → summaries → SSE → UI | end-to-end demo; Δ vs B0 |
| S3 | Security, limits, content safety, attack corpus | ASR table; 0 exfil; limit tests |
| S4 | Gateway, caches, dashboards | cost/latency panels; cache hit/wrong-hit |
| S5 | Deploy, Trust page, backups | public URL; restore drill passed |
| — | 10-user validation | ≥ 70% useful; kill/pivot rule |
| S6 | Clarify, Decide, Simplify, star/share/deep links | ask-rate ≤ 25% |
| S7 | Keys, multi-user controls, ease layer | limit/abuse tests; PWA installable |
| S8 | Trip Compare | D9 pass; privacy test |
| S9 | ML (M3/M5/M1), forecast, artifacts/drift, weekly report | sMAPE vs baseline; ECE |
| S10 | Refine + MCP, admin SQL | tool-selection accuracy; EX + block rate |
| S11 | k6, L1 drill, docs, demo | latency/throughput table per rung |

## 8. Architecture decisions
| ID | Decision | Revisit when |
|---|---|---|
| ADR-01 | Modular monolith, one image for api/worker | a module needs separate scaling beyond the shared `ml` service |
| ADR-02 | Postgres + pgvector as the only data store | benchmark shows a dedicated vector DB wins decisively |
| ADR-03 | Cards are the unit of discovery | chunk-level indexing improves descriptive-query nDCG |
| ADR-04 | Quarantined reader / orchestrator split | never relax |
| ADR-05 | Workflows + one bounded Refine agent; multi-agent rejected (no task needs it) | a task with unknown path appears |
| ADR-06 | No login; anonymous signed sessions + free keys | abuse or product needs accounts |
| ADR-07 | Read-only toward the outside world | a feature needs writes → human approval + scoped tool |
| ADR-08 | Index-first; live web under hard caps | a paid search quota is adopted |
| ADR-09 | SSE, not WebSockets | bidirectional streaming needed |
| ADR-10 | Pages proxy + Funnel origin | custom domain or managed edge available |
| ADR-11 | Two Redis instances (state vs cache) | single managed Redis with namespaces and no eviction of state |
| ADR-12 | Location: tap-only, rounded, never stored; adapters with cache and quota guard | paid/self-hosted routing adopted |
| ADR-13 | Transit times sourced + map links, not computed | licensed transit feed integrated |
| ADR-14 | Text-to-SQL admin-only; no public document/URL fetching | strong isolation and a user need exist |
| ADR-15 | Postgres FTS in production; from-scratch BM25 as reference | corpus outgrows FTS quality |
