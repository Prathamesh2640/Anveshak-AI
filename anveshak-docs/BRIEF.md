# ANVESHAK (अन्वेषक) — Project Brief

**Read this first.** One page of what we build, for whom, what is mandatory, and what is deliberately *not* built. Details: `BLUEPRINT.md` (architecture), `SPEC.md` (requirements, API, data), `SETUP.md` (step-by-step), `REVIEW.md` (why v3 looks like this).

## 1. Pitch
Describe what you want in plain words (English, Hindi or Hinglish). Anveshak returns the **best few sources** — articles, videos, podcasts, papers — ranked, summarised with **verified quotes**, or an honest **"I couldn't find a good match"**. Open web app, open API, no login.

**Launch focus:** learning and career resources (tech and non-tech), and "which option saves me time/effort" decisions (including A→B trip comparison). A narrow, strong start beats "any topic".

## 2. Problem and success measures
Finding the right resource takes 30–90 minutes across search, video and podcast apps; chatbots answer fluently but invent sources.

| Measure | Target |
|---|---|
| Time to first useful result | p50 ≤ 2.5 s to first cards; user finds a useful source ≤ 30 s |
| Useful-result rate (👍 ÷ rated) | ≥ 70% on real user tasks |
| False-answer rate (answered when it should abstain) | ≤ 5% |
| Cited-claim precision (quote verified) | ≥ 95% |
| nDCG@10 vs baseline B0 ("search API top-5 + LLM summary") | B0 + 10 pts |
| Injection attack success (content manipulation) | ≤ 1%; exfiltration/tool abuse 0 |

## 3. What the user sees
1. One box → type → cards stream in within seconds (title, source, level, time, *why it matched*, a badge for what the summary was based on).
2. Vague input → at most **one tap question** (skippable); otherwise it proceeds and shows its assumptions.
3. Unanswerable → clear **not found**, closest items, and "I'll try to add this topic".
4. "Which is better / how do I get from A to B?" → **Compare & Decide**: sourced options with pros/cons, plus drive/cycle/walk times for trips ("typical, no live traffic") and a link that opens a maps app for live transit.
5. Follow-up: "which of these suits a beginner?" → **Refine** answers from the current results.
6. `/trust` shows live quality, safety and latency numbers; `/docs` is the open API.

## 4. Identity — no login
| Question | Answer |
|---|---|
| Who can use it? | Anyone. Web: a signed **anonymous session** (cookie, 30-day sliding). API: keyless "try-it" (3/day) or a **free self-serve key** (no email, bot-check at creation). |
| History? | Stored against the session for 30 days; **star** a result to keep it; **export** (JSON) and **delete my data** anytime. Clearing cookies loses it (by design). |
| Personal data held | None by design: no email/name/password; queries scrubbed of PII patterns; IPs only as salted daily-rotating hashes; location never stored. |
| Login later? | Optional Accounts module; schema already has a nullable `user_id`. Not built now. |

## 5. Limits — nobody gets unlimited access
| | Web session | Keyless API | Keyed API |
|---|---|---|---|
| Searches / min · / day | 4 · 20 | 1 · 3 | 10 · 100 |
| Live-web lookups / day | 2 | 0 | 10 |
| Trips / day | 10 | 0 | 50 |
| Concurrent streams | 1 | 1 | 2 |
| Share links / day | 10 | 0 | 20 |
Also: per-IP daily cap 200 and 60 requests/min, session creation 10/h/IP, bot-check step-up on suspicious behaviour, **global daily LLM pool and live-web cap** (hard stops; service degrades to index-only), admin kill switches. Why these numbers: free tiers allow only tens of live web searches a day and ~1,000 LLM-backed searches a day in total (`REVIEW.md` §2).

## 6. Features (IDs stable across docs; hours = realistic focused build)
**Tier 1 — MUST (≈ 95–110 h; MVP slice ≈ 40–50 h)**
| ID | Feature | Hours |
|---|---|---|
| F1 | Describe-to-discover, **index-first** (seeded corpus; live web only under budget) | 12 |
| F2 | Hybrid retrieval (Postgres FTS + vectors, RRF) + cross-encoder re-rank + calibrated relevance | 10 |
| F3 | Grounded summaries; every claim carries a verified quote | 8 |
| F4 | Abstention (FOUND/PARTIAL/NOT_FOUND) + demand-driven crawl of missing topics | 4 |
| F5 | Minimal web app + open API (`/docs`, SSE or JSON) | 6 |
| F6 | Anonymous sessions, history, export, delete | 5 |
| F7 | Security and abuse layer (quarantined reader, sanitiser, injection scanner, output filter, SSRF-safe fetch, limits, bot-check, kill switches, content safety) | 14 |
| F8 | LLM gateway: 2 tiers, cascade, fallback, caches, single-flight, cost ledger, budgets | 10 |
| F9 | Evals + CI gates against B0 | 10 |
| F10 | Monitoring: Prometheus, Grafana, Telegram alerts, `anv-admin trace` | 6 |
| F11 | Public Trust page | 4 |
| F12 | Free deployment (home host, Cloudflare Pages proxy, Tailscale Funnel), backups | 6 |

**Tier 2 — SHOULD (≈ 55–70 h; add in this order)**
| ID | Feature | Hours |
|---|---|---|
| F13 | Clarification (rules first; learned gate only with ≥ 200 labels) | 5 |
| F14 | Compare & Decide | 3 |
| F15 | Simplify + Hinglish | 2 |
| F20 | Star, share links (WhatsApp preview), deep links | 4 |
| F25 | Trip Compare (From/To, tap-only "use my location", routing times, sourced transit guidance, map links) | 8 |
| F26 | Multi-user controls: keys, plans, quotas, abuse rules, admin CLI | 8 |
| F16 | ML: calibrator (M3), injection scanner benchmark (M5), clarify gate (M1, optional) | 6 |
| F17 | Usage forecasting (feeds the budget governor) | 3 |
| F18 | Model artifacts: checksums, cards, drift check, weekly improvement report | 6 |
| F19 | Feedback → eval-candidate flywheel | 3 |
| F22 | **Refine** agent + MCP server (3 read-only tools) | 8 |
| F23 | Admin-only metrics Q&A (guarded Text-to-SQL CLI) | 3 |
| F24 | Scale drill L0→L1 | 4 |
| F27 | Ease: templates, Hindi UI, installable PWA, developer snippets | 6 |

**Tier 3 — OPTIONAL:** Ask a Document (keyed only), serving/quantisation lab on free GPUs, optional cloud-container deploy, embedder/reranker fine-tune, Accounts (login) module.

**Deliberately not built:** public Text-to-SQL, anonymous PDF/URL fetching, voice input, low-bandwidth mode, session transfer, notes CRUD, reading-plan agent, framework bake-offs, Kubernetes manifests, fair-share scheduler, abuse ML model, A/B platform, Phoenix/OpenTelemetry stack.

## 7. UI — as simple as possible
**One box.** Mode is auto-detected; a small "Trip" link opens From/To. Six screens only: Search & results · History · Trust · Developers (keys, snippets) · Privacy & takedown · Settings popover. Card actions: Open ↗, 👍, 👎, "⋯" (Star, Share, Simplify). Logo and icons in `brand/` (Devanagari **अन्वेषक** + **ANVESHAK**, seeker's-lens mark).

## 8. Mandatory controls before going public
1. Untrusted web text is read only by a **tool-less quarantined LLM call**; the planner never sees raw page text.
2. Sanitise fetched content; scan chunks with an injection classifier; drop flagged chunks.
3. Every summary claim is quote-verified or dropped; output filter allows only retrieved URLs, no images/HTML.
4. SSRF-safe fetcher; only provider/feed URLs are fetched; no user-supplied URL fetching.
5. Limits above, bot-check step-up, concurrency caps, global budgets, kill switches.
6. Content-safety policy and legal checklist (YouTube 30-day data rule, attribution, takedown) implemented.
7. Per-service secrets; security state (bans, rate limits, revocations) in a non-evicting store; admin only on the private network.
8. Evals pass the CI gates; Trust page, alerts and backups live; **restore drill passed**; rollback rehearsed.

## 9. Weekly improvement loop
Instrument → weekly report (failure clusters, metrics vs last week and B0) → fix **one** thing → eval gate → staged flag rollout → add the failure as a regression test → changelog with metric deltas.

## 10. Scale story
**L0** single host (default) → **L1** `docker compose up -d --scale api=3 --scale worker=2` with the shared `ml` service → **L2** worker/ml on a second machine (documented) → managed Postgres/Redis and a container platform (documented). Code is 12-factor and stateless; scaling is configuration.

## 12. Build order (realistic focused hours)
| Sprint | Focus | Hours |
|---|---|---|
| S0 | Repo, compose, API skeleton, sessions, CI stub | 8 |
| S1 | Adapters + **B0 baseline** + eval seed | 10 |
| S2 | Index → retrieval → re-rank → abstain → summaries → SSE → minimal UI (**MVP slice**) | 35 |
| S3 | Security + limits + content safety + attack corpus | 17 |
| S4 | Gateway/caches + dashboards + alerts | 16 |
| S5 | Deploy + Trust page + backups + eval gates → **public URL** | 14 |
| — | **Validation with 10 users** (`REVIEW.md` §10) before Tier 2 | 10 |
| S6 | Clarify, Decide, Simplify, star/share/deep links | 14 |
| S7 | Keys + multi-user controls + ease layer | 14 |
| S8 | Trip Compare | 8 |
| S9 | ML (M3/M5/M1), forecast, artifacts/drift, weekly report | 18 |
| S10 | Refine agent + MCP, admin SQL | 11 |
| S11 | Load tests, scale drill, docs, demo | 10 |
