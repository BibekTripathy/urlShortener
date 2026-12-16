# urlShortener — current plan (as of 2026-12-16)

## Where things stand

- **`dev` (GitHub):** development happens here. A push to `dev` deploys the dev website, `shrtdev.bibektripathy.com` (Vercel project `urlshortener-dev`, with its own database and no Redis).
- **Production:** v0.2.4 from `main` (see CHECKLIST, "Release v0.2.4"). v0.2.3 (`c5017e7`) ran before it and is the rollback target, by Instant Rollback only. Promotion is the owner's decision.
- **`main`:** the production branch. v0.2.3 was tagged on it; v0.2.4 is fast-forwarded to and tagged on it by the release steps in CHECKLIST. It replaced the v0.1 prototype that it held before.
- **M8:** merged into `dev` and live. Open: the manual checks in CHECKLIST.
- **Privacy notice:** shipped in v0.2.3 and is in v0.2.4: the `/app/privacy` page, its links and the docs (see CHECKLIST, "Privacy notice (v0.2.3)").
- **Link password minimum, logout wording and session generation (2026-12-16), in v0.2.4:** new link passwords must be 8–128 characters (was 4; links with 4–7 characters still unlock). "Log out everywhere" says it does not revoke API keys. Migration `0009` adds `users.session_gen`, so "log out everywhere" and enabling 2FA also reject same-second cookies; password change and reset now bump it too (see CHECKLIST, "Password change and reset bump the session generation (2026-12-16)"). See CHECKLIST, "Link password minimum, logout wording, session generation (2026-12-16)".
- **Dedup cleanup (no behaviour change), in v0.2.4:** a refactor series (`c46281e..beeba55`) that removes duplicated helpers in the backend, frontend, redirector and CLI, moves the link and domain routes to `routes_links.py`, and adds shared vectors for short codes and cache keys. Tests: backend 1116 passed (2 skipped), frontend 214, redirector 52, CLI 53. See CHECKLIST, "Dedup cleanup (no behaviour change)", and the skipped items below.
- **Security and robustness fixes (bug list, 2026-12-15), in v0.2.4 (developed on `dev` from `1dc7ae2`):** five bugs fixed: the short in-process cache TTL when several instances run without Redis (`MEMORY_CACHE_TTL_MULTI_SECONDS`), a global per-link password-unlock budget (`UNLOCK_LINK_RATE_LIMIT_PER_MINUTE`), target URL validation (userinfo, local and private targets, malformed hosts, shared vectors in `testdata/target_url_vectors.json`), revocable sessions ("log out everywhere" and sessions stamped on 2FA enable, migration `0008`), and the capped Redis click-event list (`CLICK_EVENTS_MAX`). Root causes and tests are in `results/DEVLOG.md`; the checklist is CHECKLIST, "Security and robustness fixes (2026-12-15)". Open: the three manual checks on dev. Bug 5a is documented, not changed; 5c was already done (B16).

**Deploys.** Two Vercel projects, both linked to `BibekTripathy/urlShortener` and using the same `vercel.json`: `urlshortener` (production) builds only `main` and serves `s.bibektripathy.com`; `urlshortener-dev` (dev website, created 2026-12-10) builds `dev` and serves `shrtdev.bibektripathy.com`. The release flow: bump the version on `dev`, fast-forward `main` to `dev`, then tag `vX.Y.Z` on `main`. The production branch of `urlshortener` is `main`, already set: a push to `main` built and went live automatically. See README, [Two projects: production and dev](README.md#two-projects-production-and-dev).

**Shared database: resolved by the split.** Previews of the production project are skipped (its Ignored Build Step builds only `main`), so no other branch migrates the production database. The dev project has its own Neon database (initially empty) and no Redis (see CHECKLIST). Never point the dev project at the production database.

**Rollback.** Once the database is at `0007`, roll production back with Vercel **Instant Rollback** to the existing production deployment, never a Redeploy or rebuild of M7: a fresh build of M7 (`85b70fd`) fails with `Can't locate revision identified by '0007'`. The same applies to any release older than the newest migration. See README `## M8 rollout notes`, step 1.

## Decisions (agreed)

1. **Login required** to create links. So accounts come right after the foundations, since every link needs an owner. No manage tokens, no "claim anonymous links" endpoint. Old v0.1 links keep `owner_id = NULL`: they still redirect, but nobody can edit them.
2. **No country/geo data** in analytics.
3. **Email verification and password reset deferred.** They will use Resend later (M8). Leave room for `users.email_verified_at`. Done in M8.
4. **No unique-visitor tracking.** Totals and per-day counts only.
5. **Deploy after all features are built.**
6. **Register `409` for a taken email is accepted.** `POST /register` reveals that an address is registered. It is rate limited per IP and per email (README, Enumeration policy). Email-gated signup (no account until verified, no auto-login) was considered and not taken.
7. **Existing links are not rechecked** against the new target-URL rules. The rules apply to new and edited URLs only.
8. **Link password minimum is 8** for new passwords (max 128, spaces kept, not stripped). Existing shorter passwords (4–7 characters) keep working.
9. **Session revocation scope.** Same-second revocation is closed for every path: log out everywhere, 2FA enable, password change and password reset all bump `users.session_gen`; the `iat` checks remain as a second layer.

## Build order

M0a → M0b → M1a → M1b → M2 analytics → M3 QR → M4 edit/delete → M5 custom domains → M6 bulk → M7 security + Go redirector → M8 accounts, API keys, abuse reports, logs/metrics, CLI

## Process for every step

- Small steps, one at a time (backend and frontend separately where it makes sense).
- Every step adds tests.
- If a test fails: **first** log it in `results/DEVLOG.md` (test, error, root cause), **then** fix it and add a "Fix:" line. Investigate; don't retry blindly.
- Finish green with `bash scripts/run_tests.sh` (+ `ruff check`, `npm run lint`, `npm run build`), update README, one commit per step.

---

## M0a — Migrations + cache delete (backend)

- `uv add alembic`; `backend/alembic.ini` + `backend/migrations/`:
  - Async `env.py` that reads the URL from Settings, unless the Config already has `sqlalchemy.url` set (tests set it).
  - `target_metadata = Base.metadata` and `render_as_batch=True`, for SQLite ALTERs.
- Revision `0001` is the baseline: the current `links` table plus the unique index `ix_links_code`.
- `app/init_db.py` runs `alembic upgrade head` through `asyncio.to_thread(command.upgrade, …)`, keeping the wait-for-DB retry loop.
- Lesson: `env.py` uses `asyncio.run`, so calling it from inside a running loop fails.
- **Existing DBs without `alembic_version`:**
  - Only `links` present (a v0.1 DB): stamp `0001`, then upgrade.
  - `users` also present (a dev DB made by `create_all`): stamp `head`.
- Keep `create_all` (`auto_create_tables`) for tests and dev.
- The Dockerfile copies `alembic.ini` and `migrations/`.
- `Cache` protocol, `MemoryCache` and `RedisCache` gain `delete(code)`.
- **Tests:**
  - Cache delete, and that deleting a missing key is a no-op.
  - Upgrade head on a temporary SQLite file, then `compare_metadata` reports no diffs and `downgrade base` works.
  - `init_db` on a fresh DB, run twice to check it's idempotent.
  - Stamping a v0.1 DB.
  - Lesson: build a true v0.1 DB by upgrading to `0001` and dropping `alembic_version`. Don't use `create_all` for it.

## M0b — Routing (frontend + nginx)

- Problem: nginx sends every `/[A-Za-z0-9_-]{3,32}` path to the API as a short code, so SPA pages must live under `/app/*`.
- `react-router` v7 (`npm install react-router@7`; plain install now pulls v8).
  - `App.tsx` is the router shell (shared header/footer), wrapped in `BrowserRouter` in `main.tsx`.
  - `pages/Home.tsx` is the old App body.
  - `/app` redirects to `/`; unknown paths show `pages/NotFound.tsx`.
- nginx: add `location = /app` and `location ^~ /app/`, both `try_files … /index.html` with `Cache-Control: no-cache`.
  - Don't use a bare `^~ /app`: it would also capture short codes like `/apple`.
- Add `"app"` to `RESERVED` aliases in `schemas.py`.
- **Tests:**
  - Backend: alias `app`/`APP`/`App` returns 422.
  - Frontend: `/` renders the form, `/app` renders home, `/app/does-not-exist` renders NotFound with a link home.
  - Existing tests are wrapped in `MemoryRouter`.

## M1a — Accounts backend

- Dependencies: `argon2-cffi`, `pyjwt`, `email-validator`.
- **Model and migration `0002`:**
  - `users(id, email unique, password_hash, created_at)`. Email is stored stripped and lowercased.
  - `links.owner_id`: nullable FK to users, indexed.
- **Config:**
  - `SECRET_KEY`: random with a warning if unset in dev. Compose requires it.
  - `SESSION_DAYS=7`, `COOKIE_SECURE=true`, `LOGIN_RATE_LIMIT_PER_MINUTE=10`.
- **Auth:**
  - Argon2 hashing, run in a thread. Passwords are 8–128 characters.
  - The session is a JWT (HS256, `sub`, `exp`) in the cookie `shrt_session`: httpOnly, SameSite=Lax, Path=/, Secure per config.
  - CSRF: cookie-authenticated POST/PATCH/PUT/DELETE must send `X-Requested-With: XMLHttpRequest`, otherwise 403.
- **Endpoints:**
  - `POST /api/v1/auth/register`: 201 and sets the cookie. A duplicate email returns 409.
  - `POST /api/v1/auth/login`: wrong password and unknown email both return the same 401 "invalid email or password". For unknown emails, verify against a dummy hash so timing matches.
  - `POST /api/v1/auth/logout` returns 204. `GET /api/v1/auth/me` returns the user, or 401.
  - Login and register are rate-limited per IP **and** per email (429).
- **Links:**
  - `POST /api/v1/links` requires login and the CSRF header, and sets `owner_id`. Its rate limit is keyed by user id.
  - `GET /api/v1/links?limit=20&offset=0` returns `{items, total}`: own links only, newest first, at most 100.
  - `GET /api/v1/links/{code}` is owner only. Everyone else, and owner-less v0.1 links, get 404.
  - `GET /{code}` redirect stays public.
- **CORS:** `allow_credentials=True`; methods GET/POST/PATCH/DELETE; headers Content-Type and X-Requested-With; explicit origins only.
- **Tests:** register, duplicate, weak password, bad email; login and its failure cases; cookie attributes; logout; `/me`; anonymous create (401); missing CSRF header (403); `owner_id` set; another user's link (404); pagination; login rate limit; expired or tampered JWT; migration to `0002` and back down to `0001`.
  - Lesson: with httpx's test client, set the JWT via an explicit `Cookie` header. A jar cookie on host `test` is silently not sent.
  - Keep a valid-token returns 200 sanity check, so the tests can't pass for the wrong reason.
  - Lesson: `tests/` is not a package, so use `from conftest import …`.
- Verified on real Postgres 2026-12-02 (local `postgres` binaries, no Docker): `upgrade head` → `downgrade base` → `upgrade head`, `downgrade 0001` → `upgrade head`, `alembic check` clean.

---

## M1b — Accounts frontend

- Pages `/app/login`, `/app/register` and `/app/dashboard`. The dashboard lists my links with search and sorting by clicks or date, using `GET /api/v1/links`.
- API client: `credentials: 'include'`, plus `X-Requested-With: XMLHttpRequest` on every mutating request. Handle 401 by redirecting to login.
- Auth state comes from `GET /auth/me` on load. The header shows login/register or email and logout.
- The shorten form appears only when logged in; otherwise show a prompt to log in. The local-storage "recent" list is replaced by the dashboard.
- **Tests:** form validation, login success and failure messages, redirect on 401, dashboard rendering and pagination, header state.

## M2 — Click analytics

- **Data:**
  - `clicks(id, link_id FK indexed, ts indexed, referrer_host, device, browser, os, source)`. No IP and no full user agent.
  - The user agent is reduced to buckets by a small built-in parser: desktop, mobile, tablet or bot.
  - Keep `links.clicks` as a fast counter. Bots are recorded but not counted.
- **Write path:** the redirect returns immediately, and a background task inserts the click and bumps the counter in one transaction.
- **API:** `GET /api/v1/links/{code}/stats?days=7|30|90`, owner only. Returns `{total, by_day (zero-filled), referrers, devices, browsers, os, sources}`, aggregated with SQL `GROUP BY`.
- **Frontend:** `/app/links/:code` stats page with an inline SVG line chart (no chart library), breakdown lists and a range toggle. It's linked from the dashboard.
- **Tests:** user-agent parsing table, click row written on redirect, bot excluded from the count, aggregation and zero-fill, owner-only access, frontend render.

## M3 — QR codes

- `GET /api/v1/links/{code}/qr?format=svg|png&size=…` using `segno` (pure Python). It encodes `short_url?src=qr`, so the redirect records the source as "qr" in analytics. It's owner only and cacheable.
- **Frontend:** QR preview on the stats page and dashboard, with SVG and PNG downloads.
- **Tests:** valid SVG and PNG output, unknown code returns 404, bad format returns 422, `src=qr` is recorded.

## M4 — Edit / delete

- `PATCH /api/v1/links/{code}` accepts `url` and/or `expires_at` (null means never). The code itself can't change. It uses the same URL validation as create.
- `DELETE /api/v1/links/{code}` is a soft delete (`deleted_at`). Redirects then return **410 Gone**, and the code stays reserved.
- Owner only. Both operations call `cache.delete(code)`, so the change is live immediately. With Redis this applies across workers; the in-memory cache only applies per process.
- **Frontend:** edit dialog and a delete confirm, on the dashboard and stats page.
- **Tests:** non-owner gets 404 or 403; an edit applies to the next redirect (cache invalidated); a deleted link returns 410 even on a cache hit; validation.

## M5 — Custom domains

- `domains(id, hostname unique, owner_id, verified_at, verification_token, created_at)`. The primary `BASE_URL` host is seeded as the default row.
  - `links.domain_id` becomes NOT NULL, and uniqueness moves to `(domain_id, code)`. This needs a data migration.
- **Verify:** the user sets the TXT record `_shrt-verify.<host>` to a token and adds a CNAME to the service. `POST /api/v1/domains/{id}/verify` checks it with `dnspython`. Unverified domains never redirect.
- **Redirects** are looked up by `Host` header. Cache keys become `host:code`. On a custom host, `/` redirects to the main site, and `/app`, `/api` and docs are not served.
- The loop check covers every verified domain. `POST /links` accepts a `domain_id`, which must be owned and verified.
- **API:**
  - `GET`/`POST`/`DELETE /api/v1/domains` and `POST /api/v1/domains/{id}/verify`.
  - Deleting a domain that still has links returns 409, unless `?delete_links=true` is passed.
  - `GET /api/v1/domains/allowed?domain=` is for Caddy on-demand TLS at deploy time.
- **Frontend:** domains page with DNS instructions and verify status, and a domain picker in the shorten form.
- **Tests:** verification with a mocked resolver; unverified host returns 404; the same code on two domains; cache isolation; loop check; ownership; the `allowed` endpoint.

## M6 — Bulk creation

- `POST /api/v1/links/bulk` takes up to 100 items `{url, alias?, expires_in_days?, domain_id?}` and requires login.
  - Results are reported per item. Each item gets its own savepoint, and the response is always 200.
  - The rate limit counts each item.
- `GET /api/v1/links/export.csv` streams my links. Cells starting with `= + - @` are guarded against formula injection.
- **Frontend:** paste URLs or upload a CSV (`url[,alias,expires_in_days]`), preview with validation, submit, then a per-row results table with a CSV download.
- **Tests:** a mixed valid, invalid and duplicate batch; 101 items returns 422; auth required; per-item rate limit; CSV escaping; frontend CSV parsing.

## After M6

Deploy: VPS + docker compose, Caddy in front for TLS (including on-demand TLS for custom domains), Resend for email verification and password reset (M8).

## M8 — Accounts, API keys, abuse reports, logs and metrics, CLI

Branch `feat/m8-accounts-api-abuse`. A shared foundation lands first (data model, settings,
`access.py`, `email.py`, `crypto.py`, stub routers, no-op observability hooks), so the feature
agents then work in separate files against fixed seams.

**Status:** complete (head `af35214` on `feat/m8-accounts-api-abuse`), merged into `dev`, live in production as v0.2.1 (2026-12-10). Test counts at `af35214`: backend 1011 passed and 2 skipped (1013), frontend 198, redirector (Go) 50, CLI (Go) 53, all green; ruff, oxlint, tsc and go vet clean. Production promotion is manual and is the owner's decision.

**Known limitations**

- Open: CLI `--domain` takes a numeric domain id, which the web UI does not show.
- Open: the preview Disable plus cache test.
- Open: the docker compose Prometheus scrape check. The Docker image build can't reach PyPI in the dev sandbox; GitHub CI runs the docker smoke test.
- Trade-off: the forgot-password per-email budget can be exhausted by anyone (mail-bomb guard).
- Trade-off: MAX_ACTIVE_API_KEYS can be exceeded by a few concurrent creates.
- Trade-off: `/metrics` and `/healthz` answer on custom domains (Docker; `/metrics` needs the token).
- Trade-off: NUL isn't checked in path parameters.
- Trade-off: a runaway API key also drains its owner's browser rate budget.

### M8 foundation
Migration `0007` (additive, PostgreSQL-checked), settings, `access.py` / `email.py` / `crypto.py`, auth routes moved to `routes_auth.py`, stub routers, disabled links folded into the cache flag, observability hooks placed, nginx `/metrics` and request ID, docs skeleton. Behaviour of every existing flow is unchanged.

### M8 A account security
Done. Email through Resend (console fallback), verification links that POST from the SPA, password reset and change with global logout (`password_changed_at` vs the JWT `iat`), TOTP 2FA with hashed recovery codes, a signed `shrt_mfa` cookie for the two-step login, a replay guard on the last accepted step, and the frontend pages plus Settings → Security. Account flags reach the SPA through `GET /auth/me` only; register and login keep their M7 response shape.

### M8 B API keys
Done. `shrt_<prefix>_<secret>` keys (SHA-256 at rest, shown once) with scopes `links:read`,
`links:write`, `stats:read`; Bearer auth on the link endpoints only (`access.require_link_scope`), key
CRUD cookie-only under `/api/v1/keys`; per-key rate budget; throttled `last_used_at`; Settings ->
API keys UI. See README `### API keys (B)`.

### M8 C CLI
Done. `cli/` (own Go module, binary `shrt`): `auth login|logout`, `create`, `list`, `info`, `edit`,
`delete`, `stats`, `qr`, `bulk`, `export`; API key via hidden prompt or stdin, config file 0600,
`--json`, exit codes 0-6. CI job `cli`, test report `results/cli-go-test.json`, release workflow on
`cli/v*` tags. Open: `--domain` needs a numeric domain id the UI does not show. See README
`## Command-line tool (C)`.

### M8 D reports and moderation
Done. Public `POST /api/v1/reports` (always 202, honeypot, HMAC'd network bucket, per-day dedupe by unique constraint, per-bucket limiter), admin queue under `/api/v1/admin` gated on `is_admin` and 2FA, disable / enable through `links.disabled_*` with an immediate cache rewrite and an owner email, the "disabled by a moderator" 403 page and the report links, and the SPA Report page, admin queue and badge. Logic in `moderation.py`; routes stay thin.

### M8 E logs and metrics
Done: JSON access log with request IDs and a redaction filter plus a flow test that fails on
any leaked secret; Prometheus `/metrics` (counters and histograms, token-protected, Docker only,
multiprocess across the 4 workers); the Go redirector forwards and logs the same request ID.
The redaction test's `FLOWS` list covers the A, B and D flows (1509146).

### M8 bug fixes
BF1: the flaky test of 2026-12-02 was an environment leak, not timing: tests that build `Settings(...)` directly also read the shell (`DATABASE_URL_UNPOOLED`, `VERCEL_URL`, `VERCEL=1`) and `.env`. An autouse conftest fixture now strips them (regression test `test_hermetic_env.py`), and `scripts/run_tests.sh` runs `pytest -rf` so any future failure names itself.

`MemoryRateLimiter` now prunes empty keys, sweeps expired ones and caps the table with LRU eviction; `RedisRateLimiter` is an exact sliding window (Lua on a sorted set, prefix `rl2:`) so a client can't double its budget across a window boundary. Rollout: during a deploy old and new code count separately for one window.

BF4: checklist clean-up.

### M8 integration fixes
- 4e1a3ca: the frontend `mockApi` defaults `GET /api/v1/keys` to an empty list.
- 0c788da: the moderation tests opt out of the verified-email gate.
- 113f398: the stale bearer test uses the real verification policy.
- 79ac36c: the api.ts comment says 403, not 410.
- 5287f8b: `Retry-After` on every API 429.
- 1509146: the log-redaction test covers the A/B/D flows.

### M8 bug hunt
- f837612: an unverified registrant of an ADMIN_EMAILS address isn't promoted.
- 37f0c0b: the Go redirector no longer sends X-Request-ID twice on proxied responses.
- 715e55d: non-ASCII digits as a 2FA code no longer cause a 500.
- 13846da: change-password retires outstanding reset links.
- 620ad57: the CLI warns before sending the API key over plain http.

### M8 review fixes
- 012408e: admin rights decided live from ADMIN_EMAILS, never from users.is_admin; no startup sync.
- 61c1e99: API key calls also spend the owner's rate-limit bucket.
- ed91760: hide_parameters plus scrubbing `[parameters: ...]` from logs.
- 0ab676b: a login in flight doesn't survive a concurrent password reset.
- 11a0c38: the cache entry after an owner edit is built from a fresh read.
- f603f38: NUL bytes in free-text inputs give 422.
- f966bbe: the SPA strips single-use tokens from the address bar.
- 9a4b408: docs for these.

## Resend delivery hardening (follow-up to M8)

A follow-up to M8, live in production with M8 (v0.2.1, 2026-12-10). In `backend/app/email.py`: up to 3 attempts per email with backoff on transient errors (network, timeouts, 429 rate limit, 409 concurrent, 5xx), `retry-after` honoured and capped at 5 s, one `Idempotency-Key` per email reused across retries, and non-retryable errors (quota 429s, 400/401/403/404/405/422, 409 invalid) failing fast. One WARNING per retry on `shrt.email`. Documented in README `### Email (A)` and CHECKLIST `## Resend delivery hardening`. Manual check after promotion: one reset email from production, confirmed in the Resend log.

---

## Dedup cleanup (no behaviour change)

Done on `dev` (`c46281e..beeba55`). Items and IDs are in CHECKLIST, "Dedup cleanup (no behaviour change)". Skipped on purpose, do not redo (reasons in CHECKLIST):

- Backend: B6, B8, B13, B15, B17.
- Frontend: F2, F4, F9.
- Redirector: G1, G4.
- CLI: C3, C9, C10.
- Not covered by the shared vectors: the nginx request-ID pattern (low).

## Open decisions

None. The register enumeration and link-password minimum questions are decided (see Decisions 6 and 8).

## Open bugs

- **B14 (open, do not fix): the short URL is built two ways.** `routes_links.short_url` (formerly `main.short_url`) returns `base_url.rstrip('/') + "/" + code` for the primary host, so a path in `BASE_URL` is kept, and it uses the `BASE_URL` scheme for custom domains (http in local dev). `moderation.short_url_for` (`backend/app/moderation.py`) returns `scheme://host/code`, which drops a `BASE_URL` path, and always uses https for custom domains. Public output can therefore differ, for example admin reports and emails versus API responses, when `BASE_URL` has a path or in local http dev.
