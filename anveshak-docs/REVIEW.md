# ANVESHAK (अन्वेषक) — External Examiner's Report

**Subject:** the complete project as documented in v2 (`BRIEF`, `BLUEPRINT`, `SPEC`, `SETUP`).
**Reviewer stance:** independent examiner; the brief was to find what is real-world-fit, what exists only to look complex, what can be misused or overused, and what is simply wrong.
**Outcome:** every finding below was **applied** to the documents (now v3). Nothing in this report is left for you to "shred" later; where a feature was removed, the reason is recorded here so the decision is auditable.
**Date:** 2026-12-08

---

## 0. Verdict

| Dimension | v2 | v3 | Examiner's note |
|---|---|---|---|
| Problem–solution fit | 6 | 8 | Real problem. v2 promised "any topic, any format" against Google/YouTube/answer engines — unwinnable. v3 launches **focused** (learning, career and "which option saves me time" decisions; English + Hindi/Hinglish) and adds a user-validation protocol (§10). |
| Scope discipline | 3 | 7 | 27 features, 10 models, 34 experiments, 13 screens for one developer. v3 cuts to a spine (§5–6). |
| Architecture vs. real constraints | 5 | 8 | v2 ignored free-tier unit economics: live web search credits support tens of searches a day, not "open to everyone". v3 is **index-first** with hard live-web budgets (§2). |
| Abuse / misuse resistance | 5 | 8 | Biggest v2 gaps: keyless API as free LLM proxy, public Text-to-SQL, anonymous URL/PDF fetching, security state in an evictable cache, secrets leaked to every container, cross-site API use. All closed (§3–4). |
| Security design | 7 | 8 | Quarantined-reader design was and remains the strongest part. |
| AI/ML rigor | 7 | 8 | Fewer models, each with a reason. Calibrated abstention + quote verification are real differentiators. |
| Feasibility / time realism | 3 | 7 | v2 estimated ~75 h for work that realistically takes 3×. v3 re-estimates and defines a 40–50 h vertical slice (§10). |
| Operations realism | 5 | 7 | Home-host "99% availability" was not credible; monitoring stack was disproportionate. |
| UX simplicity | 4 | 8 | 13 screens, 3 modes, 5 filters, multiple toggles → 6 screens, one box (§8). |
| Documentation | 7 | 8 | Complete but bloated and contained untested artifacts (Kubernetes manifests). Trimmed; legal/safety gaps closed. |

**One-paragraph assessment.** The core idea — describe what you want, get a few ranked sources with proof, or an honest "not found" — is sound, differentiated and demonstrable. The *packaging* in v2 was a showcase checklist: it added features (public Text-to-SQL, PDF chat, voice, session transfer, eight ML models, fair-scheduling, Kubernetes) that no user asked for and that either created attack surface or maintenance debt. v3 keeps what a stranger would rely on and what proves engineering depth, removes the rest, and fixes concrete defects.

---

## 1. Method

1. Read all four documents end to end; traced every feature to a user problem or a requirement; traced every external dependency to its terms.
2. **Verified against current documentation (2026-12):** Cloudflare Workers/Pages Functions free limits; Caddy dynamic upstreams; YouTube API Services policies; openrouteservice terms and quotas; Nominatim usage policy; Tailscale Funnel plan terms; Tavily/Exa free allowances (earlier searches).
3. Walked 20 abuse cases (§3) as a hostile user would.
4. Re-derived capacity from the free-tier numbers (§2).
5. Re-read every config template for security and operability mistakes (§4).

---

## 2. Real-world test: unit economics

A public service on free tiers has hard ceilings. These are the numbers that decide what "open to everyone" can mean.

| Resource | Verified / configured allowance | Consequence |
|---|---|---|
| Tavily search | ~1,000 credits/month ≈ **33 searches/day** | A search that fans out to 3–5 queries burns a day's credits in ~10 requests. v2's fan-out was unaffordable. |
| Exa | small monthly credit; stops when exhausted | same |
| YouTube Data API | daily quota; `search.list` is expensive (~100 units) → on the order of 100 searches/day | video discovery must come from the RSS-seeded index, not live search |
| openrouteservice | free plan limits per endpoint (directions in the low thousands/day, 40/min; geocoding about 1,000/day) | ~3 directions + ≤2 geocodes per trip → hundreds of trips/day at best, less if the gateway enforces lower |
| Cloudflare Pages Functions | **100,000 requests/day**, 10 ms CPU, no wall-time cap while the client stays connected, 50 subrequests | fine for streaming; but an attacker can burn the 100k/day and take the API path down (availability risk, not a bill) |
| Free LLM APIs | per-provider RPM/RPD (measure) | formula below |

**Capacity formula** (unchanged): `max_searches_per_day = R / ((1 − h) × C)`. With an index-first design, cards already exist, so `C` ≈ 2–3 LLM calls (intent + 1–2 summary calls) instead of 4–6. Illustration with R = 2,000, h = 0.4, C = 3 → ~1,100 searches/day, i.e. roughly **50–100 daily users at 10–20 searches each**. That is the honest size of a free-tier service.

**Design decisions that follow (applied):**
1. **Index-first retrieval.** Answer from the pre-seeded index (RSS feeds, channel feeds, podcast feeds, HN/arXiv adapters). Call a live web API **only** when index confidence is low **and** a global daily live-web cap and a per-principal cap allow it.
2. **Demand-driven crawl.** A `NOT_FOUND` records the (PII-scrubbed) topic in `index_requests`; the nightly ingestion prioritises frequently requested missing topics. "Not in my index yet" becomes a product feature, not a failure.
3. **Limits sized to capacity** (SPEC §5.3): anonymous web session 20 searches/day (≤ 2 live-web), keyed 100/day (≤ 10 live-web), keyless "try-it" API 3/day. v2's 60/500/2,000 per day summed to many times the real pool.
4. **No speculation or hedging against paid-credit/LLM quota.** v2's speculative web retrieval and hedged LLM calls multiplied scarce calls; speculation is now own-index only.

---

## 3. Misuse and overuse register

| ID | Abuse case | v2 exposure | v3 control |
|---|---|---|---|
| A1 | Use the service as a **free LLM** ("write my essay") | Scope gate only | Scope gate + no free-form chat endpoint; "Refine" agent can only act on the current result set; refusals counted by the abuse rules |
| A2 | Quota exhaustion by scripts (cost/DoS) | Keyless API at 60/day/IP | Keyless try-it 3/day/IP-hash, index-only; keys need Turnstile at creation; per-session, per-IP, global caps; kill switches; degrade to index-only |
| A3 | Scraping / reselling the API | 500–2,000/day plans | `max_results ≤ 10`, no deep pagination, key limits, fair-use terms page |
| A4 | IP rotation / clearing cookies | per-IP + cookie | Session creation 10/h/IP + Turnstile; global budget governor is the backstop; residual risk accepted and monitored |
| A5 | Carrier-grade NAT (many Indian users share an IP) causes false blocks | per-IP limits would block legit users | per-session is primary; per-IP daily cap generous (200); challenge before ban; contact route for appeals |
| A6 | Anonymous **arbitrary URL fetch** (open proxy / internal scanning) | `summarize_url`, URL imports | **Removed.** Only URLs from providers/feeds are fetched, through the SSRF-safe fetcher |
| A7 | Malicious PDF upload (parser exploits, storage abuse) | anonymous PDF upload | **Removed** (optional Tier-3 module, keyed only) |
| A8 | **Public Text-to-SQL** (guard bypass, `set_config` principal override) | open endpoint | **Removed from the public product**; admin-only CLI over aggregate views |
| A9 | MCP abuse | 6 tools incl. URL fetch | 3 read-only tools, same limits as REST, key header optional |
| A10 | Harmful-content queries (weapons, self-harm, CSAM-adjacent, extremism, doxxing) | one-line scope gate | Content-safety policy: refuse / caution / crisis-resource responses, blocked prompts feed abuse score, logged scrubbed (SPEC §8.8) |
| A11 | Index poisoning / SEO prompt injection | quarantine + scanners | unchanged **plus** seeded-source allowlist, per-domain quarantine on injection spikes |
| A12 | Share-link spam/phishing | unlisted links | snapshot contains only our generated fields; `noindex`; 10 links/day; expiry; revoke |
| A13 | Cookie/session theft | HttpOnly cookie | unchanged; low-stakes data; denylist in durable store |
| A14 | Admin takeover | token + separate port | tailnet-only + token; no reuse of the token elsewhere (see D-05) |
| A15 | Secrets exposure via compromised container | every container got every secret | per-service environment, least privilege (D-01) |
| A16 | Security state eviction (bans, denylist, rate limits) | one Redis with `volatile-lru` | separate `redis-state` (no eviction, AOF) and `redis-cache` (LRU) (D-02) |
| A17 | Location data misuse | tap-only, not stored | plus rounding to ~100 m before any third-party call and disclosure on the Privacy page |
| A18 | Burn the 100k/day Pages Function cap to take the API down | not considered | documented as an accepted availability risk with a cheap mitigation path; static fallback page; cache static assets |
| A19 | Cross-site abuse: other websites call our API from visitors' browsers | CORS `*` on stateless endpoints | **Removed**; CORS only for our own origin; developers use keys server-side |
| A20 | Copyright / takedown complaints | none | takedown page + `anv-admin tombstone <url>`; quotes ≤ 25 words; link-out only |

---

## 4. Defects and mistakes found in v2 (all fixed in v3)

| ID | Sev. | Finding | Fix applied (where) |
|---|---|---|---|
| D-01 | **High** | `env_file: [.env]` gave every container the Postgres **superuser**, owner and BYPASSRLS passwords | Per-service `environment:` lists; api gets only the app-role secrets (SETUP §5.2) |
| D-02 | **High** | One Redis with `volatile-lru` held rate limits, bans and session denylist — all TTL'd, therefore **evictable under memory pressure** | Two instances: `redis-state` (noeviction + AOF) and `redis-cache` (allkeys-lru) (SETUP §5.2, BLUEPRINT §4.14, ADR-11) |
| D-03 | **High** | Public Text-to-SQL relied on the AST guard to stop `set_config('app.principal', …)`; the DB role could set it | Public feature removed; admin-only over `pub` views (SPEC §2.4/§8.4) |
| D-04 | **High** | Capacity/quotas not reconciled with free-tier credits (see §2) | Index-first, live-web caps, new limits (SPEC §3/§5.3, BLUEPRINT §3.4/§5.3) |
| D-05 | Med | Grafana admin password was set to `ADMIN_TOKEN` (credential reuse) | `GRAFANA_ADMIN_PASSWORD` |
| D-06 | Med | `postgres-exporter` used the superuser | dedicated `anv_monitor` role with `pg_monitor` |
| D-07 | Med | Backup **private key stored on the same host** as the encrypted backups | Restore drill requires `AGE_KEY_FILE` supplied at run time; key kept in the password manager and one offline copy |
| D-08 | Med | From-scratch BM25 held in-process per api worker → memory duplicated per replica, stale after ingestion, not scalable | Production lexical search = Postgres FTS; the from-scratch BM25 stays as a tested reference/benchmark in `lab/` |
| D-09 | Med | `lingua-language-detector` can load very large models; unnecessary for en/hi/Hinglish | Script-ratio heuristic (Devanagari vs Latin) + intent LLM |
| D-10 | Med | Hedged LLM calls and speculative web retrieval spend scarce quota | Removed / own-index only |
| D-11 | Med | `read_only: true` containers with libraries that write caches would crash | `HOME=/tmp`, tmpfs cache dir (SETUP §5.2) |
| D-12 | Med | CI ran a full Docker + live-LLM eval on **every PR** (slow, flaky, burns quota) | PRs run `eval-lite` on recorded fixtures; live `eval-smoke` runs on `main` before publish and nightly |
| D-13 | Med | Trip rule R3 ("cycle ≤ 1.3 × drive") almost never fires; R4 arbitrary; Intent carried a `use_current_location` flag although location is client-initiated | Rules reduced to R1, R2, R5, R6, R7; flag removed (SPEC §7.1/§7.5) |
| D-14 | Med | YouTube API data may be stored for **at most 30 days** (refresh or delete); required notices and "independent value" not documented | Video cards TTL ≤ 30 d; Privacy page carries the required YouTube/Google notices (SPEC §8.8) |
| D-15 | Med | Persisting search-API results may breach provider terms (unverified) | Persist only URLs we fetched ourselves + our derived cards; never provider snippets; terms checklist (SPEC §8.8) |
| D-16 | Med | openrouteservice: attribution text differed from the terms; base hostname is being migrated; route geometry must not be stored; coordinates sent to a third party | Exact attribution string; `ORS_BASE_URL` configurable; store only distance/duration for 24 h; coordinates rounded to 3 decimals; disclosure |
| D-17 | Low | Voice input uses the browser's speech service (audio leaves the device) — contradicts "nothing stored/sent" promise | Removed |
| D-18 | Low | 99% availability claim on a home machine; A/B tests on tiny traffic are statistically meaningless | Target 98% "demo-grade"; replaced by offline replay + staged flag rollout |
| D-19 | Low | Phoenix + OpenTelemetry stack disproportionate for ~1k searches/day | `anv-admin trace <run_id>` from `runs.stage_ms` + `llm_calls`; Prometheus + Grafana remain |
| D-20 | Low | Effort estimates ~2–3× optimistic | Re-estimated (BRIEF §6/§12) |
| D-21 | Low | Untested Kubernetes manifests, framework bake-offs, multi-agent bake-off listed as deliverables | Removed (untested artifacts are liabilities) |
| D-22 | Low | Four plans, fair scheduler, abuse "ML" model | Two plans, concurrency caps, rule-based abuse points |
| D-23 | Low | `/s/*` share pages indexable | `noindex`, `Cache-Control` short, unlisted |
| D-24 | Low | Daily-rotating IP salt prevents multi-day abuse tracking | Documented trade-off (privacy over persistence); ban list keyed by session as well |

---

## 5. Feature verdicts

| ID | Feature | Verdict | Reason |
|---|---|---|---|
| F1 | Describe-to-discover (cards, index-first) | **Keep** | The product. |
| F2 | Hybrid retrieval + cross-encoder rerank + calibration | **Keep** (Postgres FTS in production) | Measurable quality gain; the from-scratch BM25 is retained as a validated reference. |
| F3 | Grounded summaries + quote verification | **Keep** | The trust differentiator. |
| F4 | Abstention (FOUND/PARTIAL/NOT_FOUND) | **Keep** | Honest failure is the second differentiator. |
| F5 | Web app + API | **Keep, tightened** | Keyless try-it (3/day) + free self-serve keys. |
| F6 | Anonymous sessions + history | **Keep, simplified** | Device transfer removed (rare, extra attack surface); export + delete stay. |
| F7 | Security layer | **Keep, trimmed** | Removed the extra "alignment-check" LLM pass (cost, little gain over schema + quote verification). |
| F8 | Gateway/router | **Keep, simplified** | Two tiers + cascade, fallback, caches, single-flight, ledger. No hedging, no predictive classifier. |
| F9 | Evals + CI gates | **Keep, right-sized** | Smaller datasets; PR = fixtures, main = live smoke. |
| F10 | Monitoring | **Keep, right-sized** | Prometheus + Grafana + Alertmanager (Telegram). No Phoenix/OpenTelemetry. |
| F11 | Trust page | **Keep** | Cheap, credible, differentiating. |
| F12 | Free deployment | **Keep (demo-grade)** | Honest SLO. |
| F13 | Clarification | **Keep, rules first** | ML gate only if ≥ 200 labelled cases exist. |
| F14 | Compare & Decide | **Keep** | Real, frequent need; cheap. |
| F15 | Simplify + Hinglish | **Keep** | Serves the actual audience. |
| F16 | Classical ML | **Trim** to M3 calibrator, M5 injection scanner (benchmarked/thresholded), M1 clarify gate (optional), M7 forecaster, plus embedder/reranker bake-off | Dropped M2 router classifier, M4 prior blend, M6 abuse model, M8 intent fast-path: premature, unjustified by data. |
| F17 | Forecasting | **Keep, light** | Feeds the budget governor and alerting; small module. |
| F18 | Registry / governance / drift | **Trim** | Versioned artifacts + checksums + model card + eval gate; one weekly PSI check. Shadow/canary state machine removed. |
| F19 | Feedback flywheel | **Keep** | Cheapest source of real labels. |
| F20 | Saved items + share | **Simplify** | A star on a result + share links; notes CRUD removed (browser bookmarks do this). |
| F21 | Ask a Document | **Defer → Tier 3, keyed only** | Commodity feature, anonymous file parsing is a liability. |
| F22 | MCP + agent | **Reframe** | A bounded **Refine** agent ("which of these suits a beginner?") over the current result set, using 3 read-only MCP tools. A real use for an agent. |
| F23 | Text-to-SQL | **Cut from public; keep admin CLI** | No user value, highest-risk surface. Still demonstrates guardrails. |
| F24 | Scale drills | **Trim** to L0 → L1 (tested) | L2 documented; L3/L4 as notes; no Kubernetes manifests. |
| F25 | Trip Compare | **Keep, narrowed** | Competes with a maps app on live transit and loses; its value is *deciding between options with sourced reasoning plus computed drive/cycle/walk times and a hand-off link*. Rules simplified. |
| F26 | Multi-user management | **Reduce** | Two plans (anon, keyed), per-principal concurrency, budget governor, rule-based abuse points, admin CLI, kill switches, usage metering. |
| F27 | Ease & adoption | **Trim** | Keep deep links, share + OG preview, templates, Hindi UI, installable PWA, developer snippets. Cut voice (privacy), low-bandwidth mode (premature), Postman export (OpenAPI import exists). |
| F28+ | Tier 3 | Kept only: serving lab (optional), cloud deploy (optional), Accounts note. **Cut:** `.ics` planner, framework bake-offs, multi-agent bake-off, embed widget, route map view. |

**Useless or low-value functions removed:** `explain_ranking` tool, `summarize_url` tool, `/openapi-collection`, session transfer endpoints, `POST /documents*`, `POST /sql/ask`, `agent_ro` views and `anv_sql_ro` role, saved-items notes CRUD, voice input, low-bandwidth mode, fair scheduler, M2/M4/M6/M8, adaptive LLM listwise rerank (default off, not built), HyDE (off by default), hedged requests, alignment-check pass, Phoenix/OTel, PgBouncer profile (not needed at L1), Kubernetes manifests.

---

## 6. Over-engineering shred list

| Concept | Why it was there | Why it goes / shrinks |
|---|---|---|
| Model zoo (8 classical models + registry state machine) | Breadth for its own sake | Each model must beat a rule/baseline on real labels; four don't have labels or a baseline gap. |
| Fair-share scheduler, weighted queues, aging | "Multi-user" sophistication | At ~1k calls/day, per-principal concurrency + global budget is sufficient and testable. |
| Hedged requests / speculative retrieval | Latency polish | Multiplies scarce quota; gains seconds only when quota is abundant. |
| A/B platform | MLOps vocabulary | Traffic too small for significance; replace by offline replay + staged rollout. |
| Observability stack (Phoenix, OTel, Alertmanager, 3 exporters) | "Production-grade" | Keep Prometheus + Grafana + Alertmanager + node exporter; the rest is ceremony. |
| Scale ladder L2–L4, k8s manifests | Scale story | Keep what is tested (L0, L1); describe L2+ in one paragraph. |
| Framework bake-offs (LlamaIndex/Haystack/DSPy) | "Cover maximum frameworks" | A comparison nobody uses; adds dependencies. LangGraph is used only where interrupt/resume is real. |
| 34 experiments, 10 datasets | Thoroughness | 14 experiments, smaller datasets, same rigor on what ships. |
| 4 plans with weights | Looks like SaaS | Two plans are enough. |

---

## 7. The spine that stays (and why it is worth it)

1. Cards + index-first retrieval, hybrid ranking, cross-encoder rerank, **calibrated** abstention.
2. Quarantined reader + quote verification + output filter — the injection defence that actually bounds damage.
3. Open web app and API with hard, explainable limits.
4. Gateway with cascade, fallback, caches, single-flight and a cost ledger.
5. Evals against baseline B0 with CI gates; public Trust page.
6. Improvement loop: weekly report → fix one thing → verify → release → regression case.
7. Compare & Decide and Trip Compare as concrete, sourced decision help.
8. Minimal but real MLOps: checksummed model artifacts, model cards, drift check, forecast-driven budget.

---

## 8. UX review — "must not feel like a burden"

**Burden test (every screen must pass):** zero required decisions before the first result · one primary action · no modal except the bot challenge · no jargon · every error says what happened and what to do · works one-handed on a phone.

| v2 | v3 |
|---|---|
| 13 screens, 3 mode chips, filter rows, toggles (voice, bandwidth, simplify, share, save, transfer) | **6 screens:** (1) Search & results (clarify, decision brief, trip all inline), (2) History (star, export, delete), (3) Trust, (4) Developers (keys, snippets), (5) Privacy & takedown (static), (6) Settings popover (language, theme, memory) |
| Mode chips Discover/Compare/Trip always visible | **One box.** Mode is auto-detected. A small "Trip" link opens From/To for people who want it. |
| Filters row, reading-order strip, assumption chips always present | Assumption chips appear only when the system assumed something; type tabs (All/Articles/Videos/Podcasts) only; numbered cards read as the reading order |
| Result card with 8 actions | Open ↗, 👍, 👎, and a "⋯" menu (Star, Share, Simplify) |
| Location button prominent | Inside Trip only; explainer line; typed fallback always works |

**Copy rules:** plain English/Hindi, short sentences; NOT_FOUND says "I couldn't find a good match" and offers closest + what's missing + "I'll try to add this topic" (demand-driven crawl).
**Accessibility:** WCAG 2.2 AA, keyboard-first, reduced motion, readable contrast, Devanagari-safe fonts.
**Brand:** Devanagari **अन्वेषक** with Latin **ANVESHAK** and a seeker's-lens mark in indigo with a saffron dot. Delivered in `brand/`: `logo.svg/png`, `logo-dark.svg/png`, `mark.svg` (app icon), `icon-192/512.png`, `icon-maskable-512.png`, `favicon-32.png`. Letterforms are converted to outlines (shaped conjuncts preserved), so they render the same on every device.

---

## 9. Documentation review

| Gap in v2 | Closed by |
|---|---|
| No content-safety policy | SPEC §8.8 + `config/safety.yaml` |
| No legal/terms checklist (YouTube 30-day rule, ORS attribution, Nominatim, search-API terms, copyright takedown) | SPEC §8.8, SETUP Part 19 |
| Privacy notice content unspecified | SPEC §2.7 / §8.8 (what the Privacy page must say, incl. YouTube/Google notices and location disclosure) |
| No validation plan with real users | §10 below, BRIEF §12 |
| Untested artifacts (k8s) | removed |
| Setup path too long for first launch | SETUP "Core path" (Parts 1–10, 12, 13, 15–17, 19) separated from extended parts |
Volume was trimmed by removing cut features across all four documents.

---

## 10. Feasibility and validation

**Re-estimated effort (focused hours, realistic):** Tier 1 ≈ 90–110 h; Tier 2 ≈ 55–70 h. v2's "46 + 42" was optimistic by roughly 2×.
**Definition of the MVP slice (≈ 40–50 h):** anonymous session → index-first retrieval (seed ~1k cards) → rerank + calibration → grounded summaries → FOUND/NOT_FOUND → SSE → minimal UI → B0 comparison → public URL. Everything else is added only after this slice passes the test below.

**Validation protocol (do before Tier 2):**
1. Recruit 10 people (5 non-IT, 5 IT; at least 3 Hinglish-first).
2. Each brings 3 real "I need to find X" tasks.
3. Measure: time to first useful source (target ≤ 30 s vs their usual 5+ min), useful-result rate (≥ 70% of tasks), whether NOT_FOUND was understood (≥ 8/10), and "would you use it again this week?".
4. **Kill/pivot rule:** if fewer than half prefer it to their usual method on their own tasks, narrow further (e.g., Hinglish learning resources for IT careers) rather than adding features.

---

## 11. Residual risks (accepted, monitored)

| Risk | Why accepted | Watch |
|---|---|---|
| Free-tier terms change | unavoidable at $0 | monthly `quotas.yaml` re-measure |
| Home-host uptime/power | demo-grade SLO (98%) | uptime monitor; static fallback page |
| Pages Function 100k/day can be exhausted by an attacker | availability risk, not cost | request counts; caching; escalation path = paid plan (not free) |
| IP rotation and cookie clearing defeat per-actor limits | global budget is the backstop | abuse events, quota alerts |
| No system is injection-proof | design bounds damage | ASR table each release |
| Tailscale Personal plan is non-commercial; Funnel bandwidth is unpublished | non-commercial use | revisit if monetised |

---

## 12. Change log v2 → v3

| Document | Principal changes |
|---|---|
| `BRIEF.md` | Rewritten: focused launch, realistic hours, limits table, removed features list, simple-UI section, validation |
| `BLUEPRINT.md` | Index-first policy (§3.4); two Redis; no hedging/predictive router/alignment pass; Postgres FTS; Refine agent + 3 MCP tools; admin-only SQL; ML catalogue trimmed; registry simplified; multi-user, ease, trip sections revised; new §4.10 content safety and legal; ADRs updated |
| `SPEC.md` | Requirements, API, data model, limits, UI (6 screens), security (new §8.8), evals sizes, experiments (14), ops, env list, DoD updated; removed documents, public SQL, transfer, voice, low-bandwidth, CORS `*` |
| `SETUP.md` | Compose rewritten (per-service env, two Redis, monitor role, no Phoenix/PgBouncer), pyproject trimmed, init script roles, backup key handling, CI (`eval-lite` on PR), Core-path guide, admin CLI additions, troubleshooting |
| `brand/` | New logo set |
| `REVIEW.md` | This report |

---

## 13. Final recommendation

Build the 40–50 hour slice first, put it in front of ten people, and only then add Tier 2 in the order: clarification → Compare & Decide → Simplify → share/deep links → Trip Compare → keys and multi-user controls → ML calibration/forecast → Refine agent + MCP. Keep the Trust page honest — it is the project's strongest credential.
