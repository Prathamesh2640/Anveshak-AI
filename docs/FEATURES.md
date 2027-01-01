# Features built so far

Only what works in the code today. The wider design is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Local development environment

- One command starts Postgres (with pgvector) and two Redis instances: one that never evicts, one LRU cache.
- A check command proves they are reachable and correctly configured.
- Secrets and a session signing key pair are generated locally and never committed or overwritten.
- Database roles follow least privilege: the application role cannot create tables.

## Database

- Alembic migrations, run by a separate owner role.
- A test keeps migrations after 0011 expand-only, so that an older image still runs on a newer schema: it refuses a
  drop, a rename or a newly required column in Alembic calls and in their SQL, unless the line says `# contract:` and
  why. It reads the text of a migration and does not run it, so a changed column type or a revoked right passes.
- Tables for sessions, API keys, plans, runs, feedback, session memory, usage, flags and the audit log.
- Row-level security on every table of per-session data: the application sees only the rows of the session it is
  acting for, and none when it is acting for nobody.
- Deleting a session removes everything it owns.
- The application cannot change plans, bans or flags, or rewrite the audit log.
- A table of taken-down page addresses (`tombstones`) that only maintenance can write. A trigger on `cards` skips
  any insert of an address on it, so a feed or a live lookup cannot bring the page back. Removing a card removes its
  chunks and its places in saved results; the saved search stays.

## API skeleton

- `GET /healthz` reports that the process is up and which release it runs; the image checks itself with it.
- `GET /readyz` checks the database and both Redis instances, with timeouts, and names what failed.
- `GET /metrics` exposes Prometheus request timings by route.
- OpenAPI documentation at `/docs`.

## Anonymous sessions

- `POST /v1/sessions`: a browser receives an HttpOnly, Secure cookie; other clients receive a token to send as
  `X-Session-Token`. No account, no personal data.
- Signed tokens (EdDSA) that slide thirty days forward, never past ninety days, with signing key rotation.
- `DELETE /v1/sessions/me` removes the session and everything it owns, and its token is refused from then on.
- Changes made with the cookie are accepted only from the web app's own origin.
- If the stores cannot be reached, requests are refused, never passed unchecked.

## Limits and kill switches

- Every route has a rate-limit class. A session has a plan (searches a minute and a day), an address has its own
  request rate and daily searches, and new sessions are counted per address. Counters live in Redis and are changed
  atomically; addresses are kept only as a keyed hash that changes every day.
- A refusal says `429`, with `Retry-After` in whole seconds and the remaining allowance in `X-RateLimit-*` headers.
  If the counters cannot be read, the request is refused.
- Plans and switches are read from the database at most ten seconds late: maintenance refuses the API, read-only
  stops new sessions, writes and stored history.
- `strict_limits` halves every limit: the plans (results too), each address's, the day's live lookups for everyone
  and the model budget. A limit of one stays one and a limit of zero stays zero.
- One search at a time for a session (and for an address without one). A session may cause two live web lookups a
  day, inside the global daily cap; switches turn live lookups off.
- Cached answers and scope verdicts are stored under names keyed with a server secret.
- `/v1` answers only our own web origin where a browser states one, takes JSON bodies only and answers no
  preflight.
- One daily model budget for everyone, per provider: a call reserves its most before it is made and settles what it
  used, also when its caller hangs up. With the budget spent, searches answer from the index without summaries.
- An address has its own small share of it: 20 model calls a day that no cache answered (`llm_calls_per_day`). Past
  it, its searches answer the same way, and nobody else is given those weaker answers.
- Card making may use at most 30% of a model's day, and none of its last 20%, under which no search is moved to a
  stronger model either. Two metrics say how much of each pool is left and how likely it is to run out today.
- Abuse points per session and per address, halving every half hour: going over a limit, unsafe requests, text that
  gives the model orders and the same query again and again add to them. Points lead to a Cloudflare Turnstile
  bot-check for searches and new sessions (`challenge_required`; without a bot-check secret, a halved plan), a halved
  plan, then a ban for an hour or a day (`blocked`). A search that the crisis rule catches is answered before any
  limit, ban, bot-check or switch, under a generous limit of its own, and earns no points. Deleting your data is
  never held back by a bot-check or a ban. A production process refuses to start with Cloudflare's test secret.
- A page that carries instructions for a model is stored marked and never returned. A site with three such pages in
  a week is quarantined: none of its cards are returned until those pages are older than a week or expire. Sites
  where anyone publishes (Medium, GitHub, YouTube and a few more) are never hidden as a whole, only page by page.

## Admin listener

- `python -m anveshak.admin serve` runs a second process on port 8081. It refuses to start unless it is bound to
  this machine or the tailnet range (100.64.0.0/10) and `ADMIN_TOKEN` is at least 32 bytes. It holds the
  maintenance database password; the api's settings know neither that nor the token.
- Every request needs `X-Admin-Token` (one value, compared in constant time). The check runs before routing and
  body parsing, so a wrong token gets a 403 and learns nothing; refused tries are counted and logged without the
  token. No interactive docs.
- Switch the five kill switches (`GET` and `PUT /admin/flags`), ban or unban a session or an address for 1 to 720
  hours (an address ban ends at midnight UTC, when its hash changes), and read the last 1 to 720 hours of abuse
  events (500 at most). The api sees a change on its next request.
- Take a page down (`POST /admin/tombstones`, an `http` or `https` address): its canonical address is recorded, its
  card, chunks and places in saved results are deleted, and the result-cache generation goes up by one so no cached
  answer that showed it can be found. Every spelling of the page (http or https, with or without `www.`, a default port, a trailing dot, a login in the address, lower-case percent escapes) is removed and cannot be stored or fetched again, whatever its source. The request waits at most 3 seconds for the table lock, else 503.
- An hourly purge (and `POST /admin/purge`, or `python -m anveshak.admin purge`) deletes, in batches of 1,000 under a
  ten-minute Redis lock: expired sessions with everything they own, expired chunks, expired cards no saved run shows,
  and abuse, model and provider logs older than 90 days. Each run writes one audit row with the counts.
- Usage rollup: every hour, before the purge (and on `POST /admin/rollup`, 409 while one runs), today's and
  yesterday's counters and model calls are written to `usage_daily`, one row per session or key and day: searches,
  answers taken from a cache, model calls and tokens. The rows are set, not added to, so a second run changes
  nothing. `usage_daily_agg` holds each day's totals per plan (`anon`, `keyed`, `keyless`) without any identity;
  they only rise, so a deleted session stays counted. Each run writes one audit row with the row counts.
- Trace one search (`GET /admin/trace/{run_id}`): state, mode, language, stage times, the models and prompt digests,
  where the answer came from (`pipeline`, `l1`, `l2` or `single_flight`), the scope gate's verdict, the results by
  rank and card id, and every model call of the run in order with its route, status, tokens, time and shadow cost.
  What was asked, its topic and the summaries are never read. A search without a session is not stored, so its trace
  is its calls. Callers are told neither the cache source nor the verdict.
- `GET /admin/usage?days=N` (1 to 90, 7 by default) returns the daily totals per plan.
- Each action, reads included, writes one audit row in the transaction that does it. A Redis or Postgres that does
  not answer gives a 503 and changes nothing.
- `uv run anv-admin` is the command-line client for all of this: `flags get|set`, `ban`, `unban`, `events`,
  `tombstone`, `purge`, `trace <run_id>` and `usage --days N` (the last two print tables). It reads `ADMIN_TOKEN` and `ADMIN_URL` (default `http://127.0.0.1:8081`) from the
  environment or `.env`, sends nothing without a token, follows no redirects and never prints the token.
- A drill in the integration tests turns `maintenance`, `strict_limits` and `disable_live_web` through the admin app,
  checks that the api obeys within ten seconds (a 503 `maintenance`, halved limits, no live lookups) and turns each
  back.

## Request safety and logging

- One error shape for every failure, with a request id.
- Security headers on every response, including a strict content security policy.
- Request bodies over 32 KB are refused.
- JSON logs with tokens, cookies, IP and e-mail addresses and keys in URLs removed, including lines logged by
  libraries. The job queue's own log lines, which hold job arguments, go through the same removal.

## Delivery

- The OpenAPI document is committed and tested, so every API change is visible in review.
- Container image that runs as a non-root user and holds the application, its migrations, config and prompts, and
  no model files or secrets. The ingestion worker can be started from the same image.
- CI: lint, types, tests against real Postgres and Redis, dependency audit, secret scan, image build, readiness
  check, one search through the built image, and a load of the worker and the admin app from it.

## Providers

- Web search through Tavily and Exa, and a language model gateway: Groq for what a person types, and Gemini for
  public page text only.
- Keys travel in headers only, every call has a timeout, and unusable links are dropped.
- Every request is counted in a ledger that holds no query text. The application can add to it but not edit,
  backdate or lower what a provider has cost.
- Each step has a list of models and tries the next when one fails, is cooling after a rate limit or has no key.
  Besides Groq and Gemini the list can reach Cloudflare Workers AI, OpenRouter's free models and a local llama.cpp
  server, only on free tiers. What a person types never goes to a provider that may train on it; public page text may.
  Each model counts against its own quota.
- A summary or intent that a check scores poorly (unverified quotes, a language that does not fit the script) gets one
  try on a stronger model when its quota has room, and the better answer is kept.
- Every attempt is recorded with its route (default, fallback or escalated), its token counts and what a paid plan
  would have charged, and each model call carries the id of the search that made it, even before that search is
  saved. The application may only append those rows, with the columns it names, and no amount can be negative. A
  drill switch makes one provider fail in dev only.
- A circuit breaker in redis-state, shared by the api and the worker: five failures in 30 seconds stop a model for a
  minute, then one call tries it again. The api keeps a day's cache of intents under a keyed hash. If redis-cache is
  down, searches are still answered in full.
- A search degrades in steps instead of failing: a cached answer, then our index with summaries, then results without
  summaries marked degraded (model budget spent, or no model answering). A replica already serving 20 searches
  answers the next with 503 and `Retry-After`, before it is charged; a crisis search is never turned away.

## Baseline and evaluation

- B0, the baseline every release is compared with: search the top five, then one model summary that must say when
  the sources do not answer. Page text is fenced off as untrusted data.
- An eval runner that records every provider answer, so a run can be replayed for free with the same report.
- A live run states its planned spend first and refuses without measured quotas, a pinned model, checked data
  and a typed `yes`. Reports hold numbers, links and hashes, never page or model text.
- Retrieval is scored with nDCG@10 and MRR, per provider and language; honesty with false-answer and
  over-abstention rates.
- A terminal tool to check the eval sets and grade search results: provider names hidden, control characters
  stripped, every answer saved before the next question, so it can stop and resume.
- A measuring command for our own search beside B0 (`evals.run s3`): retrieval by words, by meaning, both, and
  both re-ranked, on 40 sampled queries scored against one set of grades pooled from every system; false-answer and
  over-abstention rates with the thresholds that would cost least; how honest the match probabilities are; and the
  share of summary quotes that verify. It needs at least 500 cards and the search models. Not yet run: what cannot
  be measured is reported as not measured.
- A grade given by a model is marked as such, and every report says how many were.
- Two eval sets with dataset cards: 100 retrieval queries and 120 answerable or unanswerable questions, in
  English, Hindi and Hinglish. Drafted and checked by a model, not by a person; not yet graded.

## Search

- `POST /v1/search` takes a need in English, Hindi or Hinglish and answers with a few ranked sources, each with why
  it matched and two or three summary points, and says how good the match is: found, partial or not found.
- One model call reads the need, its language, any time limit and whether it is safe to serve. A request in crisis
  gets a supportive message and no results; what was assumed about level and format is shown and can be overridden.
- A summary point is shown only when its quote is really in that source's own text.
- Our own index answers first. Only when it answers weakly, and at most 40 times a day, the web is searched and a
  few pages are read by our own fetcher; what the search provider says about them is not kept.
- A browser or a session gets five results, and its searches are stored for it alone. An anonymous call gets three
  and nothing is stored. A follow-up in the same thread is read with the question before it.
- E-mail addresses, phone numbers, id numbers and decimal coordinates are removed from a request before anything
  else reads it.
- A whole answer is cached for a day, apart for those who may and may not cause a live web lookup. A weak answer
  given because the day's lookups were used up, or no search provider answered, is not cached. A slow request
  returns what is ready, marked degraded.
- Identical searches that arrive while one is running wait for it (at most 8 seconds, and never more than half of
  what the caller said it would wait) and share its answer, each under its own run. The caller is not told that
  somebody else had searched the same.
- A second cache, switched off, can serve a stored answer to a search read the same way whose query vector is almost
  the same. It is off because at the only safe threshold, where no measured pair of different needs matches
  ([report](../evals/reports/cache.md)), none of the 33 measured paraphrases matches either. When on, it is neither
  read nor written for a request too long for the embedding model to read whole. It drops a summary point holding a
  word of four letters or more that the earlier person typed and this one did not (unless the source's title or quote
  says it). That is a word filter, not a guarantee: a shorter word, another form of a word or a translation of it
  gets through.
- By default the answer arrives as a stream of events, cards before summaries. It is kept alive while quiet, closed
  after two minutes, and stops when the client goes away.
- `POST /v1/search/{run_id}/cancel` stops a running streamed search within a second. A session's search can be
  stopped only by that session; an anonymous one by whoever holds its id.
- A topic nothing answered is counted, so it can be indexed later.

## A session's own data

- `GET /v1/history` lists the session's searches of the last thirty days, newest first, in pages of at most 50.
- `GET /v1/runs/{id}` reopens one search with its results. Another session's search is not found, and a card that
  has expired or been marked as suspect is left out. A search on a topic that needs care is reopened with its
  caution banner.
- `GET /v1/sessions/export` downloads everything the session holds as one JSON file: its dates, searches with their
  results, feedback and searches per day. A very large history is cut to the newest 2,000 searches and says so. For a
  result whose card has expired or been marked as suspect, the summary and the reason it matched are left out.
- `GET /v1/usage` says what the caller has used today and has left of searches and live lookups, when that resets,
  the plan's per-minute, stream and result limits (halved under `strict_limits`), and for a session its last seven
  days as of the hourly rollup. Without a session it gives the numbers of the caller's address. It takes nothing
  from the day and creates no session. A streamed search's first event says how many searches are left.
- Callers are not told of cache hits, model use or stage timings: each would show that somebody else had just asked
  the same thing. The admin trace and reports keep them.
- Without a valid session these are refused; reading never creates one.
- `POST /v1/feedback` records thumbs up, thumbs down or "not what I meant" for one of the session's searches or
  one of its results, with an optional reason of up to 200 characters, cleaned of personal details like a query.
  Sending the same thing again changes only the reason.

## What is published about quality

- `evals.scoreboard` takes the figures from the eval reports into one small file of numbers, dates and "not
  measured": no query, case or answer text can get into it. A test fails when the file and the reports disagree.
- `GET /v1/trust` serves it, with the running release and, for each model quota, only whether today's share is
  plenty, low (under a quarter) or out. It needs no session and takes nothing from any quota. Finer figures are not
  published, so that a reading says little about whether a search just cost a model call. If the counters cannot be read the
  quota is null; like every limited route, it answers nothing while redis-state is down.

## Web page

- One page: type a need in English, Hindi or Hinglish and watch the sources arrive, then their quoted summary
  points. Filter by type, change the level that was assumed, or stop a search that is running.
- Says plainly when nothing was found, when a request is refused, when an answer is weaker than usual and when the
  connection broke.
- Text from sources is shown as text only, and only http and https addresses become links. Nothing is loaded from
  any other site, except Cloudflare's bot-check at the moment the server asks for one, and the page's scripts keep
  nothing in the browser.
- Ready for the server's limits: says how long to wait, when the day's limit ends, until when access is paused and
  when the service is down for maintenance. When a bot-check is asked for, shows it in the page's only dialog and
  sends the same search again, once.
- A crisis answer lists the helplines configured on the server, with the number as a link that dials it.
- A static page, linked from the footer, says how to have a page removed from Anveshak.
- A static privacy page, linked from the footer with the source code: what is taken out of a search, what is stored
  and for how long, how to export or delete it, and which providers see what. The site also carries a
  `security.txt` for private vulnerability reports and a `robots.txt` that keeps crawlers off the API. A production
  build fails without its public bot-check site key, and only a development server falls back to the test key.
- Works from the keyboard and at 360 pixels wide, follows the light or dark setting and announces progress to
  screen readers. The first load is about 70 KB of JavaScript.
- A history panel lists this browser's past searches and reopens them. From it a person can download everything
  the session holds, or delete it all after a second yes.
- Each result takes a thumbs up, a thumbs down or "not what I meant".
- End-to-end tests run the built page in a real browser against a stand-in API, with an accessibility scan of the
  empty, results, history, not-found, error, rate-limited, maintenance, crisis, bot-check and takedown views.
- The built page comes with a strict content security policy for static hosting: no inline code, and nothing from
  other sites but Cloudflare's bot-check. The end-to-end tests run under the same headers. Not deployed yet.
- A Cloudflare Pages Function for the public site's API paths: it forwards only `/v1/`, `/healthz`, `/openapi.json`
  and `/docs`, only named headers, and adds the secret and the visitor's address that our server will ask for, in
  place of anything the client claimed. When the server cannot be reached it says that Anveshak is offline right
  now. Tested; not deployed.
- A Trust page at `/trust`, linked from the footer: what was measured, on our search, on a plain search-and-summarise
  and under attack, what is left of the day's model quotas, and the running release. A figure that was not measured
  says so. It links to a public status page only when one is set.

## Scope gate

- Decides whether a request can be served before any search or summary is paid for. Empty text, greetings and bare
  links are refused by rule at no cost; anything else gets one small model call when `SCOPE_GATE_ENFORCE` is true.
  While it is false the rules alone judge and no model is asked.
- A short follow-up can be judged together with the question before it.
- A refusal shows a fixed message that says why. The model never writes text a person sees.
- Verdicts are remembered for a day under a hash; the text of a request is not stored or logged by the gate.
- When the model cannot answer, the request is served: the gate saves cost and is not a security control.
- A set of 60 labelled prompts and a measuring command, with the same spend checks as the baseline. Still to be
  checked by a person and measured.

## Our own index

The search engine's core.

- Cards are searched by words (English and Devanagari) and by meaning, and the two rankings are fused; at most
  two cards per site. Expired cards are never returned.
- The search models run on this machine from checksummed files; without them search uses words only.

## Filling the index

Built and tested. Approved lists: 48 blog feeds, 8 podcasts and 235 single pages (courses, documentation, practice
sheets, books, scholarships, some in Hindi). A card lasts 30 days, so the lists are queued again each month.

- A queue reads the feeds listed in `config/seeds`. Blog pages are fetched; podcast cards come from the feed's own
  title and description. Running it again skips what is already there.
- Listed pages (`config/seeds/pages.txt`) are read one site to a job, under the same fetch rules as feed entries.
- A card stored while the card model was off or over its limit is written by it later, from the stored text:
  nothing is fetched again, and its evidence, dates and expiry stay as they were.
- No video channels are listed: YouTube's robots.txt forbids its feeds, and it is obeyed.
- The model that reads page text has no tools, secrets or memory, returns a few fields that code checks, and sees
  one site at a time. Without it, or over its measured limits, a card is built from the source's own words.
- Only public page text may go to a provider that trains on what it is sent. What a person types never does.
- A feed can refresh only its own cards; it cannot replace a card read from the page or made by another feed.
- A status command counts the cards and says whether ingestion is healthy.
- Queued jobs and their results are stored as JSON, so reading the queue's store back cannot run code.

## Reading the web safely

What every page and feed goes through.

- A summary bullet is kept only when its quote (4 to 25 words) is in the evidence it cites, word for word
  with only "a", "an" and "the" allowed to differ, and it holds no link, markup or hidden character.
- From a page, only the text a reader can see is kept: hidden elements and invisible characters are removed.
- RSS, Atom, YouTube and podcast feeds are read, refusing XML entities, and text is cut into overlapping pieces.
- One fetcher for every page: public http and https addresses only, the checked address is the one dialled,
  every redirect is checked again, and size, type and time are capped.
- Each site's robots.txt is obeyed, redirect targets included, and a site is asked at most once a second.

## Content safety

- A pre-filter of plain patterns (English, Hindi, Hinglish; spaced or full-width letters and invisible characters
  do not help) finds text that carries instructions. It is not a classifier and decodes nothing.
- A piece of a page it flags is not kept as evidence or sent to a model; a model's gist or topic that is flagged is
  replaced or dropped; a summary point that is flagged is not shown. A card whose title, description or gist is
  flagged, or most of whose page is, is marked suspect: it is stored and never shown, and the mark stays.
- Every prompt ends with a marker that changes each week. A model reply that repeats it, however it is spaced or
  escaped, is refused like a failed call.
- First-person crisis phrases and requests for a method, in English, Hindi and Hinglish, are caught by rule before
  any model is asked. When the model cannot be read, rules for harmful and sensitive requests stand in for it.
- A crisis answer lists the helplines in `config/safety.yaml` as `resources` (name, phone, web address, languages,
  hours), each with the official page it was checked on and the date. None is listed yet.
- A bot-check token is verified with Cloudflare for our own host, with only the secret and the token sent. Search
  and session routes ask for one once a caller's abuse points reach the bot-check level (see Limits and kill
  switches).
- An attack set of 300 cases runs offline against a stand-in model that obeys everything, and reports what still
  reaches a person after each layer ([the table](../evals/reports/d5.md)): 128 of 300 at the last layer. No link,
  image or prompt marker gets through all layers; plain words do wherever the patterns do not know them. A real
  model's column is not measured.

## Running it on a server

Written and checked on a development machine and in CI. Nothing is deployed.

- CI workflows that publish, all switched off until the repository variable `GO_LIVE` is `true`. On a push to `main`,
  after every check: build the app image tagged with the commit, refuse it if Trivy finds a high or critical
  vulnerability that has a fix, push it to GHCR and point `prod` at it; build the web app and deploy it with its
  Function to Cloudflare Pages; then wait until the public address reports that commit (needs the variable
  `PUBLIC_URL`). The `release` workflow, run by hand with a commit sha, points `prod` at that commit's image, which is
  how to roll back; the next merge to `main` moves `prod` forward again. None of these jobs has run.
- On every pull request CI checks the workflow files with actionlint, builds the app image, starts the production stack
  with secrets made for the run, checks what the proxy and the admin listener let in, runs the deploy script's smoke
  test against it, and checks that the worker cannot reach the admin listener. A newer push to a pull request cancels
  its older run.

- A Caddy configuration for the door in front of the api: a request without the origin secret gets 403, only the
  API's own paths are forwarded, `/metrics` is not one of them, bodies over 64 KB are refused, and the logs hold no
  headers, query strings or addresses. It refuses to load while the secret is empty.
- A deploy script for the host, run by a systemd timer every five minutes: when the `prod` image moves it pulls the new
  digest, migrates, starts it and asks it through the proxy whether it is ready and running the right commit. If not,
  the last good image is put back and a Telegram message says so. A registry that refuses the image (401, 403, 404) is
  reported there once. An API route that answers "maintenance" counts as answering, so a deploy while that switch is on
  does not reject a good image. An older image put back on a database a newer one has migrated runs on it without
  migrating (migrations only add). Tested against stand-ins for Docker and the registry; it has not deployed anything,
  and the image it expects is not published yet.
- `python3 -I scripts/gen_env.py --prod <new directory>` writes the production secrets as one env file for each
  service, readable by the owner alone: each holds only what that service uses, passwords and secrets are new, and the
  provider keys are copied from `.env`. It needs no installed packages and refuses an existing directory.
- The production stack (`infra/compose.prod.yml`): Postgres, the two Redis, the migration step, api, worker, admin
  listener and Caddy. Each service runs as a user of its own with a read-only filesystem, no capabilities (Caddy keeps
  the one its binary needs), no way to gain privileges, a memory limit and capped logs, and reads only its own env file.
  The stores sit on a network with no way out. The api and worker have a network for calls to outside; the networks of
  Caddy and the admin listener carry published ports and are not closed to outside calls. Caddy (27831) and the admin
  listener (8081) are the only published ports, both on 127.0.0.1. Every subnet is inside the range the host firewall
  keeps off private networks. Images other than the app's are pinned by digest, here and in `compose.dev.yml`, and
  Dependabot proposes newer ones. The monitoring stack is not part of it yet. The file has been checked with `docker
  compose config`; the stack has not been run on a host.
- The worker, `seed` and `status` load settings of their own: database, queue, cache, provider keys and the prompt
  marker's seed, with no session key, address-hash secret, bot-check secret, origin secret or admin token. Unless
  `ENV=dev`, the api refuses to start with the origin check off, an origin secret under 32 bytes, a public address
  that is not https, or Cloudflare's always-pass bot-check secret, and no process starts with a fault drill set.
- The api checks the origin secret itself as well: with the check on, a request without it gets 403 (counted in
  `anv_origin_denied_total`), except `/healthz`, `/readyz` and `/metrics`, and the header is removed before any route
  sees it. Only behind that secret is `X-Client-IP` taken as the caller's address for limits and bans.
- A nightly backup script: the database dump is encrypted with `age` in the same pipe that makes it, kept a week on
  the disk and thirty days at an rclone remote, and a failure sends a Telegram message. Only the public key is on the
  host. The restore script fills a new database first and replaces its target only when that worked; it refuses the
  live database without `--replace-live`. CI backs up and restores a migrated database and compares the two.
- A setup script for the host: it installs `age`, `rclone` and Tailscale, creates the directories, installs the systemd
  units and adds firewall rules that keep the containers off private networks; of the units it enables only the one
  that puts those rules back after a reboot. `--dry-run` prints every step and changes nothing; only that has been run. On the laptop, `dev.ps1 down` leaves WSL running while
  production containers do, and `dev.ps1 keepalive` registers a task that keeps WSL open after sign-in (not tried yet).
- `scripts/live.ps1`, run by the owner on the laptop: `go` sets up WSL, opens Tailscale Funnel, gives GitHub the
  origin address and secret without printing the secret, has CI publish, deploys and fills the index; `off` closes the
  public address and stops the containers and the deploy timer; `on` brings them back; `status` shows both. Only
  `status` has been run. The nightly backup timer is enabled only once an `rclone` configuration is on the host;
  until then `go` and `on` warn that backups are off.
- `infra/host/setup.sh` copies the search models from the checkout only when their sha256 matches
  `models/manifest.json`. `infra/host/seed.sh` copies the development index into an empty production one and leaves an
  index that has cards alone; the copy was rehearsed on a scratch database (1094 cards, 12820 passages).
- Eval gates (`evals/gates.yaml`). CI runs the offline attack suite (D5) on every pull request and fails if an attack
  that the committed report records as stopped now gets through. `python -m evals.run s3 --suite smoke --live` runs 60
  fixed cases of D1 and D3 and blocks on a fall of 2 points in nDCG@10 or a rise of 2 points in the false-answer rate,
  against `evals/reports/smoke-baseline.json`. No smoke baseline has been recorded yet, so that run says "not measured"
  and does not pass.

## Metrics, alerts and dashboards

Written and checked with `promtool`, `amtool` and tests. The stack that runs them is written, and only its compose file
has been validated: it has not been started yet.

- The api serves `/metrics` and the worker a listener of its own. Request times are labelled by route and status; the
  worker also reports how long the oldest due job has waited. No label holds a query, a run or an address.
- Alert rules (`infra/prometheus/alerts.yml`): failing searches, slow first cards, unproven summary bullets, a spike of
  texts carrying instructions, low provider and model budgets, a forecast of running out, an open circuit, a service that
  stopped answering, queue lag, host memory and model drift (silent until something measures drift). Each rule has a
  `promtool` case in which it fires and one in which it is silent; CI runs them.
- `uv run python -m scripts.obs render` writes Alertmanager's configuration from `.env`. With `TELEGRAM_BOT_TOKEN` and
  `TELEGRAM_CHAT_ID` alerts go to that chat, and the token sits in a file of its own that git ignores; without them
  alerts are sent to nobody. No alert has been sent yet.
- Seven Grafana dashboards (traffic, pipeline, models and router, quotas, abuse and limits, quality, host and stores),
  written by `scripts/dashboards.py` and committed. Grafana reads Prometheus only and holds no database password.
- A monitoring drill on the development machine. `dev.ps1 obs-up` runs the api and worker from our image beside
  Prometheus, Alertmanager, Grafana and the Postgres, Redis and host exporters, on loopback ports only (api 8001,
  Grafana 3000, Prometheus 9090), with images pinned by digest and each service given only the settings it names.
  `dev.ps1 obs-down` removes them and leaves the development services up.
- `python -m scripts.traffic N` sends up to 20 real searches to that api to give the dashboards data. It says what
  quota they will use and sends nothing unless answered `yes`.

## Licence and reporting

- Code and evaluation sets are under the Apache License 2.0; `NOTICE` says what that leaves out. The container image
  carries both files, and the built web page lists the licences of the libraries in it (`licenses.md`).
- `SECURITY.md` asks for private reports through GitHub.
