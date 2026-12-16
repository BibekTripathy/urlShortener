# urlShortener — implementation checklist

Derived from `CURRENT_PLAN.md`. Each box is meant to be one small sitting.
After **every step (M0a, M0b, …)**: `bash scripts/run_tests.sh`, `ruff check`, `npm run lint`, `npm run build` → update README → one commit.
If a test fails: log it in `results/DEVLOG.md` (test, error, root cause) **before** fixing, then add a "Fix:" line.

---

## M0a — Migrations + cache delete (backend)

**Cache delete**
- [x] Add `delete(code)` to the `Cache` protocol
- [x] Implement `MemoryCache.delete` (missing key = no-op)
- [x] Implement `RedisCache.delete`
- [x] Tests: delete removes key; deleting missing key is a no-op (both caches)

**Alembic setup**
- [x] `uv add alembic`
- [x] Create `backend/alembic.ini` and `backend/migrations/` (`alembic init -t async`)
- [x] `env.py`: read URL from Settings unless `sqlalchemy.url` is already set in Config
- [x] `env.py`: `target_metadata = Base.metadata`, `render_as_batch=True`
- [x] Revision `0001` baseline: `links` table + unique index `ix_links_code`
- [x] Test: upgrade head on temp SQLite → `compare_metadata` has no diffs → `downgrade base` works

**init_db**
- [x] `init_db.py` runs `command.upgrade(cfg, "head")` via `asyncio.to_thread` (env.py uses `asyncio.run` — can't run inside the loop)
- [x] Keep the wait-for-DB retry loop
- [x] Detect DB without `alembic_version`: only `links` → stamp `0001` then upgrade
- [x] Detect DB without `alembic_version`: `users` present too → stamp `head`
- [x] Keep `auto_create_tables` (`create_all`) path for tests/dev
- [x] Tests: fresh DB init; init twice (idempotent); stamping a v0.1 DB (build it via upgrade to `0001` + drop `alembic_version`, **not** `create_all`)

**Docker**
- [x] Dockerfile copies `alembic.ini` and `migrations/`
- [x] Finish: green checks, README, commit

---

## M0b — Routing (frontend + nginx)

**Backend**
- [x] Add `"app"` to `RESERVED` in `schemas.py`
- [x] Test: alias `app` / `APP` / `App` → 422

**Frontend router**
- [x] `npm install react-router@7` (pin v7)
- [x] Move current `App` body into `pages/Home.tsx`
- [x] `App.tsx` becomes router shell with shared header/footer
- [x] Wrap in `BrowserRouter` in `main.tsx`
- [x] Routes: `/` → Home, `/app` → redirect to `/`, `*` → `pages/NotFound.tsx` (with link home)
- [x] Wrap existing tests in `MemoryRouter`
- [x] Tests: `/` renders form; `/app` renders home; `/app/does-not-exist` renders NotFound

**nginx**
- [x] Add `location = /app` with `try_files … /index.html` + `Cache-Control: no-cache`
- [x] Add `location ^~ /app/` the same way (NOT bare `^~ /app` — would swallow `/apple`)
- [x] Manually check `/apple`-style short code still hits the API _(done in M7 C compose smoke: `/apple` → 404 JSON from the API; see DEVLOG "M7 C")_
- [x] Finish: green checks, README, commit

---

## M1a — Accounts backend

**Setup**
- [x] `uv add argon2-cffi pyjwt email-validator`
- [x] Config: `SECRET_KEY` (random + warning if unset in dev), `SESSION_DAYS=7`, `COOKIE_SECURE=true`, `LOGIN_RATE_LIMIT_PER_MINUTE=10`
- [x] Make compose require `SECRET_KEY`

**Model + migration**
- [x] `User` model: `id, email (unique), password_hash, created_at` (leave room for `email_verified_at`)
- [x] `links.owner_id`: nullable FK → users, indexed
- [x] Migration `0002`
- [x] Test: upgrade to `0002` and downgrade to `0001`

**Auth core**
- [x] Email normalisation (strip + lowercase)
- [x] Password hash/verify with Argon2 in a thread; length 8–128
- [x] JWT encode/decode (HS256, `sub`, `exp`)
- [x] Cookie helper: `shrt_session`, httpOnly, SameSite=Lax, Path=/, Secure per config
- [x] `current_user` dependency (now `require_user` / `RequireUser` in `backend/app/access.py`; no separate `optional_user` exists)
- [x] CSRF check: cookie-auth mutating requests need `X-Requested-With: XMLHttpRequest` else 403

**Endpoints**
- [x] `POST /auth/register` → 201 + cookie; duplicate → 409
- [x] `POST /auth/login` → same 401 for wrong pw & unknown email (verify dummy hash for timing)
- [x] `POST /auth/logout` → 204
- [x] `GET /auth/me` → user or 401
- [x] Rate-limit login/register per IP **and** per email (429)

**Links changes**
- [x] `POST /links` requires login + CSRF, sets `owner_id`, rate limit keyed by user id
- [x] `GET /links?limit&offset` → `{items, total}`, own only, newest first, max 100
- [x] `GET /links/{code}` owner only; others & owner-less → 404
- [x] Confirm `GET /{code}` redirect still public

**CORS**
- [x] `allow_credentials=True`, methods GET/POST/PATCH/DELETE, headers Content-Type + X-Requested-With, explicit origins

**Tests** (set JWT via explicit `Cookie` header; `from conftest import …`)
- [x] Register: ok, duplicate, weak password, bad email
- [x] Login: ok, wrong pw, unknown email
- [x] Cookie attributes; logout; `/me`
- [x] Anonymous create → 401; missing CSRF → 403; `owner_id` set
- [x] Other user's link → 404; pagination
- [x] Login rate limit
- [x] Expired / tampered JWT → 401, plus a valid-token → 200 sanity check
- [x] Verify migrations on real Postgres: `upgrade head` → `downgrade base` → `upgrade head`
- [x] Finish: green checks, README, commit

---

## M1b — Accounts frontend

- [x] API client: `credentials: 'include'`, `X-Requested-With` on mutating requests, 401 → redirect to login
- [x] Auth context: load from `GET /auth/me` on startup
- [x] Header: login/register links, or email + logout
- [x] `/app/register` page with validation
- [x] `/app/login` page with success/failure messages
- [x] Home: shorten form only when logged in, else login prompt
- [x] Remove local-storage "recent" list
- [x] `/app/dashboard`: list my links with pagination
- [x] Dashboard: search
- [x] Dashboard: sort by clicks / date
- [x] Tests: form validation, login success/failure, 401 redirect, dashboard render + pagination, header state
- [x] Finish: green checks, README, commit

---

## M2 — Click analytics

**Backend**
- [x] UA parser: device (desktop/mobile/tablet/bot), browser, os
- [x] Test: UA parsing table
- [x] `Click` model `(id, link_id FK idx, ts idx, referrer_host, device, browser, os, source)` — no IP, no full UA
- [x] Migration `0003`
- [x] Redirect: background task inserts click + bumps `links.clicks` in one transaction (bots recorded, not counted)
- [x] Read `?src=` into `source`
- [x] Tests: click row written on redirect; bot not counted
- [x] `GET /links/{code}/stats?days=7|30|90`, owner only
- [x] Aggregation queries via SQL `GROUP BY`: by_day (zero-filled), referrers, devices, browsers, os, sources
- [x] Tests: aggregation, zero-fill, owner-only

**Frontend**
- [x] `/app/links/:code` stats page skeleton + range toggle
- [x] Inline SVG line chart component (no library)
- [x] Breakdown lists
- [x] Link from dashboard rows
- [x] Frontend render test
- [x] Finish: green checks, README, commit

---

## M3 — QR codes

- [x] `uv add segno`
- [x] `GET /links/{code}/qr?format=svg|png&size=` encoding `short_url?src=qr`, owner only, cache headers
- [x] Tests: valid SVG, valid PNG, unknown code 404, bad format 422, `src=qr` recorded as source
- [x] Frontend: QR preview on stats page
- [x] Frontend: QR on dashboard + SVG/PNG download buttons
- [x] Finish: green checks, README, commit

---

## M4 — Edit / delete

**Backend**
- [x] `links.deleted_at` column + migration `0004`
- [x] `PATCH /links/{code}`: `url` and/or `expires_at` (null = never), same URL validation, code immutable
- [x] `DELETE /links/{code}`: soft delete
- [x] Redirect returns 410 for deleted links (including on cache hit); code stays reserved
- [x] Both call `cache.delete(code)`
- [x] Tests: non-owner 404/403; edit visible on next redirect; deleted → 410 even when cached; validation

**Frontend**
- [x] Edit dialog (dashboard + stats page)
- [x] Delete confirm (dashboard + stats page)
- [x] Tests for both
- [x] Finish: green checks, README, commit

---

## M5 — Custom domains

**Data**
- [x] `Domain` model `(id, hostname unique, owner_id, verified_at, verification_token, created_at)`
- [x] Migration: create `domains`, seed `BASE_URL` host as default row
- [x] Data migration: backfill `links.domain_id`, make it NOT NULL
- [x] Move uniqueness from `code` to `(domain_id, code)`
- [x] Migration up/down test

**API**
- [x] `GET` / `POST` / `DELETE /domains` (delete with links → 409 unless `?delete_links=true`)
- [x] `uv add dnspython`; `POST /domains/{id}/verify` checks TXT `_shrt-verify.<host>` (+ CNAME)
- [x] `GET /domains/allowed?domain=` for Caddy
- [x] `POST /links` accepts `domain_id` (must be owned + verified)

**Redirect**
- [x] Look up link by `Host` header + code; unverified host → 404
- [x] Cache keys become `host:code`
- [x] On custom host: `/` → main site; `/app`, `/api`, docs not served
- [x] Loop check covers all verified domains

**Tests**
- [x] Verify with mocked resolver; unverified host 404; same code on two domains; cache isolation; loop check; ownership; `allowed` endpoint

**Frontend**
- [x] Domains page: add, DNS instructions, verify button/status, delete
- [x] Domain picker in shorten form
- [x] Finish: green checks, README, commit

---

## M6 — Bulk creation

**Backend**
- [x] `POST /links/bulk` schema: ≤100 items `{url, alias?, expires_in_days?, domain_id?}`, login required
- [x] Per-item savepoint, per-item results, always 200
- [x] Rate limit counts each item
- [x] `GET /links/export.csv` streaming, guard cells starting with `= + - @`
- [x] Tests: mixed valid/invalid/duplicate batch; 101 items → 422; auth required; per-item rate limit; CSV escaping

**Frontend**
- [x] Bulk page: paste URLs textarea
- [x] CSV upload + parser (`url[,alias,expires_in_days]`) + parser tests
- [x] Preview table with validation
- [x] Submit → per-row results table + CSV download
- [x] Finish: green checks, README, commit

---

## M7 — Security features + Go redirector

**Foundation (shared)**
- [x] Link columns `password_hash`, `max_clicks`, `uses` (server default 0), `flagged_at`, `flag_reason`; table `threat_urls`
- [x] Migration `0006` (additive only, `lock_timeout` on Postgres) + downgrade; `init_db` stamps pre-M7 dev DBs `0005`
- [x] Cache v2: `CachedLink` NamedTuple, JSON object under `l2:{host}:{code}`; deletes also drop legacy `l:` keys
- [x] Schemas: `password`, `max_clicks` on create/PATCH (`null` removes); `LinkOut` flags
- [x] `AppContext` + `resolve.py` / `redirect.py` / `pages.py`; stub hooks in `threats.py`, `protect.py`, `vercel_domains.py`
- [x] `httpx` runtime dependency; tests default to an offline HTTP client
- [x] Click drain tolerates a malformed / extra-key event (second writer: Go)
- [x] Frontend types + `FlagBadge` / `AccessBadges` slots

**A — Malicious-URL scanning**
- [x] `normalize_url` (scheme/host case, IDN → punycode, default ports, trailing dot, userinfo, fragment, empty path) + sha256 `url_hash`, table-tested
- [x] URLhaus feed: key in the export path + `Auth-Key` header, skipped (warned once) without a key, comments/CRLF/junk/duplicates tolerated, 50 MB streamed cap, https-only manual redirects (key header dropped off-host)
- [x] Atomic refresh: DELETE + chunked INSERT in one transaction; failed / empty download keeps the previous rows
- [x] Google Safe Browsing v4 Lookup (`X-Goog-Api-Key` header, ≤ 500 URLs per request, normalized URLs sent, matches mapped back exactly)
- [x] `scan_urls` fails open (logged, never raises); create / PATCH `422` naming source + threat; bulk scans once
- [x] `refresh_and_rescan`: keyset pages, flag + unflag, a failed source never unflags, compare-and-set updates, cache keys dropped after commit, 240 s budget (`partial`)
- [x] Docker loop with Redis lock (`SET NX EX <interval>`), off on Vercel / `THREAT_REFRESH_HOURS <= 0`
- [x] Vercel daily cron (`crons`) → `GET /api/v1/internal/threats/refresh` (`404` unset, `401` bad bearer, constant-time compare)
- [x] `403` "Link disabled" page (source named, target never shown)
- [x] Secrets never logged (httpx logger at WARNING, exception types only); tests assert it
- [x] `FlagBadge` on dashboard rows and the stats page (reason in tooltip + screen-reader text)
- [x] README section, config / env rows; DEVLOG

**B — Password-protected and max-click links**
- [x] `GET /{code}` on a password link: self-contained unlock form (`200`, inline CSS, no JS, locked-down headers, no `form-action`), everything escaped, valid `?src=` kept
- [x] `POST /{code}` unlock: urlencoded only (`415`), 4 KB cap from `Content-Length` and the streamed body (`413`), `parse_qs` (no `python-multipart`); empty `400`, wrong `401`, right `303` + `no-store` + click; `404`/`410`/`403` like `GET`; `405` + `Allow: GET` without a password
- [x] Unlock rate limit per (IP, link) on the login limiter, charged before Argon2 (`429` + `Retry-After`)
- [x] Hash and target read from the DB row (closed before Argon2); a stale cache entry is dropped and the visitor sent back to `GET`
- [x] Max clicks: one atomic `UPDATE … WHERE uses < max_clicks RETURNING url` as the first statement of its transaction; `410` when used up; password + limit spends the use at unlock
- [x] Link-preview bots get a neutral `200` page on limited links (no use, no click)
- [x] Frontend: password / max clicks in More options and the Edit dialog (set, change, remove), lock + "3/5 uses" badges
- [x] Tests: 26 backend (incl. 20 concurrent visits / unlocks, bots, rate limit, body cap, cache), 32 frontend; backend file also green on PostgreSQL 16

**C — Go redirect service**
- [x] `redirector/` Go module: GET + live plain `l2:` entry → click (`RPUSH` + `HINCRBY` in one `MULTI`, bots not counted) + `302` (`no-store`, Starlette quoting, `X-Served-By`); everything else reverse-proxied with Host and `X-Forwarded-For` preserved
- [x] Fails closed: misses, tombstones, expired / flagged / protected / limited entries, missing or unknown keys, non-GET, bad host / code, Redis errors and >100 ms Redis → proxied
- [x] Python parity ports: `request_host`, `click_event` (`?src=` last value, Python whitespace, `urlsplit().hostname` incl. IPv6 / 3.14 rules), `useragent.py` (now `re.ASCII`), Location quoting
- [x] Shared vectors `testdata/*.json` run by `go test` and `tests/test_shared_vectors.py` (UA table moved there)
- [x] Dockerfile (static build → distroless nonroot, self health check), compose service, graceful shutdown, throttled logs
- [x] nginx: short codes → redirector; exact `/healthz`, `/docs`, `/redoc`, `/openapi.json` → API; `X-Forwarded-For $remote_addr` (spoofing fix)
- [x] CI: setup-go, `go vet` + gofmt, `go test` via `run_tests.sh` (README table row), smoke test covers miss → hit, POST, `/healthz`, clicks
- [x] `bench.py --label` with before / after blocks; BENCHMARK.md "before" filled
- [x] Final before/after benchmark on one machine (lead, after merging): `results/BENCHMARK.md`, README Performance; server CPU per redirect via `scripts/bench_cpu.py`

**D — Auto-attach custom domains to Vercel**
- [x] `vercel_domains.py`: active only with `VERCEL_API_TOKEN` + `VERCEL_PROJECT_ID`; Bearer token read in one place, never logged; `?teamId=` when set; names quoted in paths
- [x] `attach` on verify: GET → add if missing (400 race → re-GET) → verify if Vercel hasn't → 422 naming the TXT record(s) / 409 another project / 502 network, 5xx, auth, quota, bad JSON; domain stays unverified on any error
- [x] `detach` on delete (verified domains only, background task): 200/204/404 fine, everything else logged, never raises, never the primary host or its aliases
- [x] Backfill CLI `python -m app.vercel_domains --backfill [--dry-run]`: one line per verified custom domain, `verified_at` never changed, exit 1 on failure
- [x] Tests (`httpx.MockTransport` for every call): unit branches, request shape, token secrecy, end to end through `/verify` and `DELETE /domains`, backfill
- [x] README "Custom domains on Vercel" (env vars, 422/409/502, detach rule, previews, backfill); finish: green checks, commit

**Integration (lead)**
- [x] Merge A–D into `feat/security-go-redirect` (README conflicts only: adjacent table rows)
- [x] `./scripts/run_tests.sh` green: backend, frontend, redirector (go test)
- [x] Docker compose smoke on the merged stack: Go fast path, password unlock and one-time links through the redirector, bot previews, cron endpoint off, clicks flushed, X-Forwarded-For spoofing closed; CI smoke extended with the password / one-time steps
- [x] Independent review of the full diff vs `dev`: 10 findings. Each is fixed or documented, with regression tests in `backend/tests/test_m7_review_fixes.py` (see DEVLOG "M7 review")
- [x] PR into `dev` (merged as PR #1, merge commit `51a7bef`)

---

## M8 — Accounts, API keys, abuse reports, logs and metrics, CLI

### M8 foundation
- [x] Migration `0007`: users (verification, password change, admin, TOTP), links (`disabled_at` / `disabled_reason`), tables `api_keys`, `user_tokens`, `recovery_codes`, `reports`; additive only, `lock_timeout` on PostgreSQL, `has_table` guards, backfill `email_verified_at = created_at`
- [x] `init_db`: `users.email_verified_at` is the sentinel (M7 create_all DB → stamp `0006`, then upgrade)
- [x] Proven on real PostgreSQL 16: 0005 → 0006 → 0007 with data, backfill, M7-style INSERTs, model/migration diff `[]`, downgrade to 0006 and back
- [x] Settings and constants for email, admins, metrics, TOTP issuer; compose passthroughs; blank (`${X:-}`) values mean unset
- [x] `crypto.py` (HKDF subkeys, Fernet, HMAC), `email.py` (Resend / console senders, `build`, `send_in_background`; console never logs bodies)
- [x] `access.py`: `Principal`, cookie session with CSRF, `iat` vs `password_changed_at` (second-resolution floor), `require_link_scope` (signature frozen for B), `RequireUser` / `RequireVerifiedUser`; `verification.ensure_verified` no-op contract
- [x] `main.py`: auth routes moved to `routes_auth.py` unchanged; stub routers (`routes_account`, `routes_keys`, `routes_reports`, `routes_admin`); `cache_link` moved to `resolve.py`; `ADMIN_EMAILS` sync at startup, register and login
- [x] Disabled links: folded into the cache `f` bit (JSON shape unchanged, Go untouched), checked in `reserve_use` and `unlock` SQL, `LinkOut.disabled`, URL edits keep it
- [x] `observability.py` no-op hooks with every call site placed; `metrics` reserved alias; nginx `/metrics` location and `X-Request-ID` map (checked with `nginx -t` and a live request)
- [x] Deps: `pyotp`, `cryptography`, `prometheus-client`, dev `lupa`
- [x] Tests: `tests/test_m8_foundation.py`, migration tests, shared fixtures (`RecordingSender`, `mail`, `strict_client`)
- [x] Docs skeleton: README sections, config table, "M8 rollout notes"

### M8 A account security
- [x] `tokens.py`: 32-byte tokens, SHA-256 only, atomic single use, 24 h verify / 30 min reset
- [x] Email verification: link opens the SPA and POSTs the token (a GET never consumes it), rate-limited resend, `ensure_verified` on create link / bulk / domain (and keys, via B)
- [x] Forgot / reset / change password: always-202 forgot with all work in a background task, per-IP and per-email limits, global logout via `password_changed_at`, fresh cookie on the current device, notice mails
- [x] TOTP 2FA: confirm-before-enable, Fernet-encrypted seed, 10 hashed recovery codes, two-step login with the signed `shrt_mfa` cookie, replay guard, attempt limits, disable needs password + code, notice mails
- [x] `SECRET_KEY` rotation documented and tested (TOTP fails closed, recovery codes still work)
- [x] Frontend: verify-email, forgot / reset pages, banner with resend, login 2FA step, Settings → Security (change password, 2FA setup / recovery codes / turn off); `/me` supplies the account flags
- [x] Tests: `test_email_verification.py`, `test_password_reset.py`, `test_totp.py`, `test_account_emails.py` and the page / banner / section tests
- [x] Docs: README `Email (A)` and `Verification, passwords and 2FA (A)`

### M8 B API keys
- [x] `api_keys` lifecycle: `POST/GET/DELETE /api/v1/keys` (cookie + CSRF only), 25 active keys max, revoke is idempotent
- [x] Key format `shrt_<prefix>_<secret>`, SHA-256 at rest, full key returned once
- [x] `Authorization: Bearer` on link endpoints by scope (`links:read`, `links:write`, `stats:read`); no CSRF header needed
- [x] 400 cookie + Bearer; 401 + `WWW-Authenticate: Bearer` for unknown/revoked/expired; 403 missing scope
- [x] Keys never reach keys, domains, auth or admin (test iterates the OpenAPI schema)
- [x] Per-key rate budget; `last_used_at` written at most once a minute
- [x] OpenAPI `ApiKey` Bearer scheme on link routes only; QR `Vary` includes `Authorization`
- [x] Settings -> API keys UI: create (name, scopes, expiry), copy-once dialog, revoke with confirmation
- [x] Tests: backend `test_api_keys.py`, `test_bearer_auth.py`; frontend `ApiKeysSection.test.tsx`, `CreateKeyDialog.test.tsx`

### M8 C CLI
- [x] `cli/` Go module (`shrt`), stdlib `flag` + one dependency (`golang.org/x/term` for the hidden key prompt); justification in README
- [x] Commands: `auth login|logout`, `create`, `list`, `info`, `edit`, `delete`, `stats`, `qr`, `bulk`, `export`, `version`
- [x] Bearer key only (no cookie, no CSRF header); key read from a hidden prompt or stdin, never argv; verified before saving; masked in errors
- [x] Config `$XDG_CONFIG_HOME/shrt/config.json` (0600 file, 0700 dir, atomic write); `SHRT_API_KEY` / `SHRT_BASE_URL` / `--base-url` override
- [x] `--json` (stdout object, errors as JSON on stderr) and exit codes 0-6 (auth 3, not found 4, rate limit 5 + Retry-After, validation 6)
- [x] Every API `429` (create, patch, domains, keys, auth, account, reports) carries `Retry-After` via `ratelimit.too_many_requests`, so the CLI can report it; `test_retry_after.py`
- [x] `bulk` CSV: local row validation with line numbers, batches of 100, exit 6 on any failed row
- [x] Tests against `httptest` (about 50); `cli` CI job; `scripts/run_tests.sh` writes `results/cli-go-test.json`, summarised in SUMMARY.md
- [x] Release workflow on tags `cli/v*`: linux/darwin/windows x amd64/arm64, `SHA256SUMS`, fixed plain release note
- [ ] Known limitation: `--domain` needs the numeric domain id, which the web UI does not show (keys cannot call `/domains`)

### M8 D reports and moderation
- [x] `POST /api/v1/reports`: always 202, honeypot, foreign hosts dropped, unknown codes kept with `link_id` NULL
- [x] No raw IPs: `ip_hash` is an HMAC of the network bucket; per-day dedupe through the unique constraint (concurrent duplicates tested)
- [x] Rate limit per network bucket (429)
- [x] Admin API (`/api/v1/admin`): cookie-only, `is_admin` and 2FA required, grouped queue, detail, dismiss, disable (reason), enable
- [x] Disable uses `disabled_at` / `disabled_reason`; the threat rescan neither sets nor clears it; URL edits keep it; owners cannot re-enable
- [x] Redirect flips to the 403 page immediately (Redis and memory cache); disabled password and limited links stay refused
- [x] 403 and unlock pages link to the report page on `BASE_URL` (also from custom hosts)
- [x] Owner email (escaped, background, failures swallowed)
- [x] Frontend: Report page, admin queue, "Disabled by moderator" badge
- [ ] Manual: disable a link from a preview deployment and re-run Disable after promotion (cache caveat, README rollout notes)

### M8 E logs and metrics
- [x] JSON logs (`logs.py`): one object per line, `ts`/`level`/`logger`/`msg` plus fields, tracebacks without locals
- [x] One access line per request from a pure-ASGI middleware (not `BaseHTTPMiddleware`): `request_id`, `method`, `route` template, `code`, `status`, `duration_ms`, `user_id`, `api_key_id`, `outcome` (hit / miss / 404 / 410 / 403 / unlock); healthz and metrics at DEBUG
- [x] Request IDs: `x-vercel-id` on Vercel, else a valid `X-Request-ID`, else generated; echoed in the response and in 5xx bodies (catch-all and 5xx `HTTPException`)
- [x] Redaction: handler filter masks secret-looking keys and shapes, URLs reduced to the host; `test_no_secret_reaches_the_logs` drives register, login, link with password, unlock, redirect, rejected Bearer header and emails, with a negative control
- [x] Redaction test extended with the flows of A (verify, forgot, reset, change password, TOTP setup/enable/MFA/recovery login), B (create key, Bearer call, wrong and revoked key) and D (report, admin disable + owner email); no leak found
- [x] `/metrics` (Prometheus, counters and histograms only): only with `METRICS_TOKEN`, never on Vercel, Bearer token via `hmac.compare_digest`, not in OpenAPI
- [x] Multiprocess mode: `PROMETHEUS_MULTIPROC_DIR` set in the Dockerfile, directory emptied at container start; merged totals tested across two real processes
- [x] Go redirector forwards the request ID to the API, sets it on its own 302s and `/healthz`, and logs it on warn / error lines; shared vectors with Python
- [x] Checked with a real `uvicorn --workers 4`: one `/metrics` response with merged totals (see DEVLOG M8 E)
- [ ] `docker compose build api` and a scrape of the compose stack: not possible in the agent sandbox (no network for `uv sync`); check once on a machine with network

### M8 bug fixes
- [x] BF1: flaky backend test (env leak into `Settings`; hermetic conftest fixture)
- [x] BF2: `MemoryRateLimiter` memory is bounded (empty keys removed, sweep, LRU `max_keys`), tested with 200k keys
- [x] BF3: `RedisRateLimiter` is an atomic sliding window (`rl2:` prefix, Lua), boundary-burst test passes

### M8 integration fixes
- [x] 4e1a3ca: frontend `mockApi` defaults `GET /api/v1/keys` to an empty list
- [x] 0c788da: moderation tests opt out of the verified-email gate
- [x] 113f398: stale bearer test uses the real verification policy
- [x] 79ac36c: api.ts comment says 403, not 410

### M8 bug hunt
- [x] f837612: an unverified registrant of an ADMIN_EMAILS address isn't promoted
- [x] 37f0c0b: Go redirector no longer sends X-Request-ID twice on proxied responses
- [x] 715e55d: non-ASCII digits as a 2FA code no longer cause a 500
- [x] 13846da: change-password retires outstanding reset links
- [x] 620ad57: CLI warns before sending the API key over plain http

### M8 review fixes
- [x] F2 + F11: admin rights decided live from the current `ADMIN_EMAILS` (plus verified email); no startup sync, `users.is_admin` never trusted
- [x] F4: API key calls pass both the key's and the owner's rate bucket
- [x] F5: `hide_parameters=True` on the engine and `[parameters: ...]` scrubbed from logs
- [x] F8: a login in flight cannot survive a concurrent password reset
- [x] F9: the cache entry after an owner edit is built from a fresh read
- [x] F10: reset / verify tokens are removed from the address bar after reading
- [x] NUL bytes in report, admin reason and key name inputs are a 422
- [x] Docs for the review fixes (9a4b408)

---

## After M6 — Deploy
- [x] Vercel deploy (serverless API + SPA; Neon + Upstash), production at s.bibektripathy.com since M8 (v0.2.1, `48ebddb`, 2026-12-10); v0.2.2 from `main` (see Release v0.2.2)
- [ ] VPS + docker compose (not used: deployed on Vercel instead; the compose stack remains for self-hosting)
- [ ] Caddy for TLS (incl. on-demand TLS via `/domains/allowed`) (not used: deployed on Vercel instead; the compose stack remains for self-hosting)
- [x] Email via Resend (M8): email verification (`email_verified_at`) and password reset — live: domain `mail.bibektripathy.com` verified, `RESEND_API_KEY`, `EMAIL_FROM` and `ADMIN_EMAILS` set on Vercel (Production and Preview), production on M8

## Resend delivery hardening (follow-up to M8)
- [x] Retry with backoff on transient errors: network errors, timeouts, `429 rate_limit_exceeded`, `409 concurrent_idempotent_requests`, `500`/`502`/`503`/`504`; up to 3 attempts per email
- [x] `retry-after` honoured when Resend sends it; every delay capped at 5 s, and a longer ask gives up
- [x] One `Idempotency-Key` (`<kind>/<uuid4>`) per email, reused on every retry with the same body (Resend keeps keys 24 h)
- [x] Non-retryable errors fail fast: `daily_quota_exceeded` / `monthly_quota_exceeded`, `invalid_idempotent_request`, `400`/`401`/`403`/`404`/`405`/`422`
- [x] One WARNING per retry on `shrt.email` (no address, body, key or response); the final failure is logged and counted once as before
- [x] Tests: retry classification, delay and cap, `retry-after` give-up, idempotency key reuse, log fields
- [ ] Manual: after promotion, send one reset email from production and confirm it is delivered in the Resend log

## Follow-up: reserved aliases in sync
- [x] Bulk preview (`frontend/src/bulk.ts`) reserves `metrics` like `schemas.RESERVED`
- [x] Bulk page vitest (`pages/Bulk.test.tsx`): a CSV row with alias `metrics` is flagged `alias is reserved` in the preview and not sent
- [x] `testdata/reserved_aliases.json` checked by pytest (`test_shared_vectors.py`) and vitest (`bulk.test.ts`)

## Release v0.2.2 (main becomes production)
- [x] README rewritten to cover every feature
- [x] `shrt.bibektripathy.com` 308 redirect to `s.bibektripathy.com` (Vercel, Cloudflare CNAME DNS only, cert issued 2026-12-10)
- [x] reserved-alias list synced (`metrics`)
- [x] version strings 0.2.2
- [x] `dev` fast-forwarded into `main`, tag v0.2.2 pushed
- [x] production deployed from `main` and verified (deployment from commit `400375a`, 2026-12-10)
- [x] Manual: set the Vercel production branch to `main` (it was already `main`: the push auto-deployed)
- [x] `urlshortener-dev` project created and linked to the repo (2026-12-10)
- [x] `shrtdev.bibektripathy.com` added to `urlshortener-dev`
- [x] Ignored Build Steps set on both projects
- [x] Manual: dev project production branch set to `dev`
- [x] Manual: new Neon database connected only to `urlshortener-dev`; dev runs without Redis (Upstash free plan allows one database, and it belongs to production)
- [x] Manual: dev project env vars set (`BASE_URL`, `SECRET_KEY`, `CRON_SECRET`, `MIGRATIONS_REQUIRED`, `ADMIN_EMAILS`; email, threat-feed keys and `VERCEL_API_TOKEN` not set)
- [x] Manual: Cloudflare CNAME `shrtdev` (DNS only)
- [x] first dev deployment verified (2026-12-10, `4644863`: fresh DB migrated 0001→0007 in the build, `/healthz` 200, `/app/login` 200, unknown code 404, no runtime errors; production skipped the `dev` push)
- [ ] CLI key masking for short prefixes (from the README audit, not started)

## Privacy notice (v0.2.3)
- [x] Privacy page at `/app/privacy` (`frontend/src/pages/Privacy.tsx`)
- [x] Footer and sidebar links to the privacy page
- [x] ShortenForm hint line linking to the privacy page
- [x] Home page line linking to the privacy page
- [x] LinkStats note on what the numbers are built from
- [x] Tests
- [x] Docs: README "Privacy and data collected" section, `/app/privacy` route table row, CHECKLIST and CURRENT_PLAN
- [x] Deployed to shrtdev and verified (`39e9f49`: dev build READY, production skipped it, served bundle `index-BHQb9msT.js` matches a local build, no runtime errors)
- [ ] Follow-up (not built): self-service account deletion and click-history erasure on link delete

## v0.2.3 release
- [x] version bumped to 0.2.3
- [x] full suites green (backend 1056 passed, 2 skipped; frontend 206; redirector 50; CLI 53)
- [x] `dev` pushed and CI green (`bbe3765`: test, cli, docker, Vercel; dev site reports 0.2.3)
- [x] `main` fast-forwarded to `bbe3765`
- [x] tag `v0.2.3` pushed (annotated, by BibekTripathy, on `bbe3765`, the commit production runs)
- [x] production deployed from `main` and verified (`dpl_B3diXSrUWgccRXDueBXp3u7pEXE9`, `bbe3765`: `/healthz` 200, `/app/privacy` serves the privacy bundle `index-BHQb9msT.js`, unknown code 404, no runtime errors; rollback target is the v0.2.2 deployment `dpl_GkfXUeqbgRrE4guWJfQz6QgS94gq`)

---

## Dedup cleanup (no behaviour change)

Merged to `dev` as a refactor series (`c46281e..beeba55`). Every item is a refactor or a test helper; no API, UI or CLI behaviour changed. Tests after the series: backend 1116 passed (2 skipped), frontend 214, redirector 52, CLI 53; ruff, oxlint, build and go vet clean. No test failed, so no DEVLOG entry.

**Backend**
- [x] Link and domain routes moved from `main.py` to `routes_links.py`, mounted right after `GET /healthz` with the same route order (S1)
- [x] `AppContext` gains `scheme` and `cname_target` (S1)
- [x] Every link cache write goes through `resolve.cache_link` (B1)
- [x] `service.is_expired` uses `models.as_utc` (B2)
- [x] `ratelimit.charge_all` (every bucket charged, no short-circuit) for auth and account MFA limits; `allow_all` unchanged (B3)
- [x] One rate-limit guard for the link routes (B4)
- [x] `account_emails.send_verification` for register and resend (B5)
- [x] `crypto.sha256_hex` behind `apikeys.hash_key` and `tokens.hash_token` (B7)
- [x] Unused constants removed: models `TOKEN_KINDS`, `REPORT_CATEGORIES`, `REPORT_STATUSES`; schemas `REPORT_CATEGORIES` (B9)
- [x] Moderation uses `crypto.REPORT_IP_PURPOSE` (B10)
- [x] Dead re-exports dropped from `main.py` (B11)
- [x] `ClickBuffer.pending_many` (one Redis HMGET): one read per link-list page and per 200 CSV rows (B16)

**Frontend**
- [x] `ConfirmDialog` for the delete-link and revoke-key dialogs; `Modal` moved to `components/Modal.tsx` (F1)
- [x] `linkLimits.ts` shared by the create and edit forms (F3)
- [x] `errorText.ts` for the shared error fallback (F5)
- [x] One `json()` helper for JSON request bodies (F6)
- [x] `useDomainChoices` hook for the domain picker (F7)
- [x] `getQr` shares `request()`'s fetch and error path (F8)
- [x] `shortHost()` in `links.ts` for scheme stripping (F10)
- [x] Unused CSS rules removed (F11)
- [x] Exports that nothing imports dropped (F12)

**Redirector (Go)**
- [x] `warnThrottled` helper for throttled warnings (G2)
- [x] Fixture's API-proxy setup shared by the tests (G3)

**CLI (Go)**
- [x] `a.api` and `linkPath` for authenticated link requests (C1)
- [x] `decodeBody` for response decoding (C2)
- [x] `readPasswordStdin` shared by create and edit (C4)
- [x] `addDomainFlag` and one `linkFlags` reset (C5)
- [x] `newTable` helper for tabwriter setup (C6)
- [x] `io.Discard` used (C7)
- [x] `Config` reused instead of the `resolved` struct (C8)

**Tests and vectors**
- [x] Shared vectors for short codes, link cache keys and click-buffer keys, run by the Go and Python tests (V1)
- [x] `h.login` helper (T1)
- [x] `assertNoKey` helper (T2)
- [x] `h.readConfig` helper (T3)
- [x] `strconv.Itoa` in the data tests (T4)
- [x] Data race fixed in `cli/data_test.go`: unlocked `h.reqs` reads use the locked accessors (T5)

**Skipped on purpose (do not redo)**
- B6: `_send_reset` vs `email._send_quietly`, because the log line would change
- B8: owner-check helpers, because they raise different exception types
- B13: `utcnow` wrapper
- B15: validators
- B17: bulk refresh N+1, not measured
- F2: `useLoad` hook
- F4: per-page auth gate, deliberate
- F9: date formatters, because invalid dates format differently
- G1: mirror functions on the hot path
- G4
- C3: output switch
- C9: `maskKey` output differs (`shrt_abcdef01_***` vs the login message `shrt_abcdef01***`)
- C10: help text is pinned by a test
- Not covered by the vectors: the nginx request-ID pattern (low)

## Security and robustness fixes (2026-12-15)

Branch `claude/wizardly-lovelace-ts4c34`, range `1dc7ae2..HEAD`. Root causes, failing tests before each fix and the fixes are in `results/DEVLOG.md`, section "Security and robustness fixes (bug list, 2026-12-15)".

**Bug 1: short cache TTL without Redis when several instances run** (2c31704)
- [x] `WORKERS` (default 1) and `MEMORY_CACHE_TTL_MULTI_SECONDS` (default 5) settings; with no Redis and (`VERCEL` or `WORKERS` > 1) the in-process cache uses the short TTL, with one startup WARNING that rate limits are per instance
- [x] Tests: another instance stops serving a stale plain entry; the Vercel and workers cases use the short TTL; the settings tests
- Production (Upstash Redis) is not affected. The dev Vercel project (no Redis) is.

**Bug 2: password unlock could be brute-forced from many addresses** (e62da2b)
- [x] Global per-link bucket `unlock:link:{id}` (`UNLOCK_LINK_RATE_LIMIT_PER_MINUTE`, default 30), charged with the per-client bucket, no short-circuit
- [x] Tests: many addresses share one link budget; the correct password is refused while the link bucket is spent (pinned trade-off); the limit is configurable
- [x] Resolved: the link password minimum is 8 for new passwords (4–7 character links keep working); see "Link password minimum, logout wording, session generation (2026-12-16)"

**Bug 3: deceptive and local/private target URLs were accepted** (4901751, cde63f0, 3400a6c, 6d3962f and follow-ups)
- [x] `validate_url` (create, bulk, PATCH) refuses userinfo (422), local and private targets (422) and malformed hosts (422, not a 500)
- [x] One range table in `service.py` and `bulk.ts`; the Bulk preview applies the same rules
- [x] `testdata/target_url_vectors.json` run by the Python tests and the vitest suite (every range edge, invisible characters, IPv4 forms)
- [x] Not retroactive; CGNAT, Teredo and DNS names are not blocked (README, Target URL rules)
- [x] `test_threats.py` spelling variant changed from a userinfo URL to a trailing-dot spelling

**Bug 4: sessions could not be revoked** (d08260f, f72ec89, 168390a)
- [x] Migration `0008_sessions_valid_after` (additive); `init_db` stamps `0007` for `create_all` databases without the column
- [x] `POST /api/v1/auth/sessions/revoke-all` (cookie only, CSRF, `204`, re-issues this device's cookie)
- [x] Enabling 2FA sets `sessions_valid_after` and re-issues the cookie
- [x] Settings > Security has the "Log out everywhere" button
- [x] Tests: `test_fix_revoke_sessions.py`; the 2FA tests use the re-issued cookie (168390a)

**Bug 5a: `allow_all` can spend the key bucket on a refused call** (fced819)
- [x] Documented in the `allow_all` docstring and in README (Rate limiting); behaviour unchanged, pinned by `tests/test_allow_all.py`

**Bug 5b: the Redis click-event list had no bound** (01e0f9c, 72eb890, 4effc63)
- [x] Redirector: `RPUSH` then `LTRIM` in one `MULTI`, `CLICK_EVENTS_MAX` (default 100000); dropped events are counted and logged once per throttle window
- [x] API: `RedisClickBuffer` capped by `click_events_max` (default 100000); `links.clicks` totals stay exact
- [x] `CLICK_EVENTS_MAX` and `click_events_max` must be positive; a bad value fails at startup
- [x] `docker-compose.yml` passes `CLICK_EVENTS_MAX` to the `api` and `redirector` services (set both from one value)

**5c: batched pending clicks**
- [x] Already done in the dedup cleanup (B16); nothing to change

**5d: register answers 409 for a taken email**
- [x] Accepted and documented (README, Enumeration policy); no code change. Email-gated signup was considered and not taken (CURRENT_PLAN, Decisions)

**Manual checks (dev, after deploy)**
- [ ] On dev, "Log out everywhere" logs out a second browser (sign in on two browsers, press the button in one, reload the other)
- [ ] On dev, enabling 2FA logs out the other sessions; the browser that enabled it stays signed in
- [ ] The migration `0008` runs on the dev Neon database on deploy (the `users.sessions_valid_after` column exists afterwards)

## Link password minimum, logout wording, session generation (2026-12-16)

Commits: backend `0de3ba0`, `88a2602`; frontend `b07914d`; "Log out everywhere" wording `0fcd080`; session generation `9d594e5`, `39f37eb`. Docs: this section and the README and CURRENT_PLAN updates.

**Link password minimum is 8 (was 4)** (0de3ba0, 88a2602, b07914d)
- [x] Passwords are 8–128 characters, spaces kept and not stripped; the check applies to NEW passwords only (create, PATCH setting a password, bulk items). Existing 4–7 character links still unlock (the unlock form has no minimum; an empty password is still `400`)
- [x] Tests: `backend/tests/test_link_password_min.py`
- [x] Frontend shared limit in `linkLimits.ts` ("Password must be 8–128 characters."), used by the create and edit forms and by a per-row check in the Bulk preview (only rows that carry a password; the Bulk page has no password column yet)
- [x] Tests: `linkLimits.test.ts`, `bulk.test.ts`, `ShortenForm.test.tsx`, `LinkActions.test.tsx`
- [x] CLI unchanged; the server validates

**Log out everywhere says what it does** (0fcd080)
- [x] Settings > Security: it signs out every other browser session, does not revoke API keys, and links to the API keys section
- [x] Test: `SecuritySection.test.tsx`

**Session generation closes the same-second gap** (9d594e5, 39f37eb)
- [x] Migration `0009_session_gen` (additive): `users.session_gen`, `INTEGER NOT NULL` with server default 0; `init_db` stamps a `create_all` DB with `session_gen` as head, and one with `sessions_valid_after` but no `session_gen` as `0008` before upgrading
- [x] Session and pending-2FA cookies carry a `gen` claim; a cookie whose `gen` differs from `users.session_gen` is rejected; a missing claim counts as 0 (cookies from before the deploy keep working until the next revocation); a non-integer `gen` is rejected
- [x] "Log out everywhere" and 2FA enable increment `session_gen` atomically in SQL and re-issue the current cookie with the new value, so a cookie issued in the same second as the revocation is rejected
- [x] Password change and reset did not bump `session_gen` at first; superseded, see "Password change and reset bump the session generation (2026-12-16)" below. Their `password_changed_at` check, and `sessions_valid_after`, are unchanged
- [x] Tests: `backend/tests/test_session_gen.py`, `backend/tests/test_migrations.py`
- [ ] On dev, a session cookie issued in the same second as "Log out everywhere" is rejected (manual check)

## Password change and reset bump the session generation (2026-12-16)

**Same-second revocation is closed for every path** (80c91b1, d6e542c)
- [x] Password change and password reset set `password_hash`, `password_changed_at` and `session_gen = session_gen + 1` in one SQL UPDATE (reset also sets `email_verified_at` in it when unset), then refresh the row
- [x] Change-password re-issues this device's cookie with the new `gen`; reset still issues no cookie and does not log in
- [x] The `password_changed_at` `iat` check (`access.issued_before_revocation`) is kept as a second layer
- [x] Tests: `test_session_gen_passwords.py` (`test_a_cookie_minted_in_the_same_second_as_a_password_change_is_rejected`, `test_a_cookie_minted_in_the_same_second_as_a_password_reset_is_rejected`, `test_the_cookie_reissued_by_change_password_carries_the_new_gen_and_works`, `test_a_pending_mfa_cookie_from_before_a_reset_is_rejected_even_in_the_same_second`, `test_a_password_change_and_a_reset_each_bump_session_gen_by_one`, `test_reset_keeps_the_verified_stamp_and_the_new_hash_alongside_the_bump`); `test_session_gen.py` `test_a_password_change_bumps_session_gen_and_reissues_the_cookie`; `test_m8_foundation.py` `test_password_change_invalidates_older_sessions_by_the_clock_floor`

---

## Release v0.2.4
- [x] version bumped to 0.2.4 (`d63f2ae`, on `dev` from `8ced7d2`)
- [x] `main` fast-forwarded to `dev` (`54a2079`, 2026-12-16)
- [x] production deployed from `main` and verified (`/healthz` ok, `/openapi.json` reports 0.2.4; tests before release: backend 1699 passed (2 skipped), frontend 423, redirector 55, CLI 53)
- [ ] tag `v0.2.4` pushed (annotated tag on `54a2079`; the push from the release session was refused, push it with `git push origin v0.2.4`)
