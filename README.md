# shrt — URL shortener

Fast, minimal URL shortener with accounts, click analytics, custom domains, API keys and abuse
moderation. It has four parts:

| Part | Folder | What it is |
|---|---|---|
| **FastAPI backend** | `backend/` | The REST API (`/api/v1`), the redirect logic, the database (SQLAlchemy 2 async, Alembic migrations `0001`–`0009`), the cache, email, threat scanning, logs and metrics. Python, managed with `uv` |
| **React frontend** | `frontend/` | A Vite, React 19 and TypeScript single-page app served under `/app`. It talks to the backend only through the REST API |
| **Go redirector** | `redirector/` | A small service that answers cached redirects for plain links itself and proxies everything else to the backend. Docker deploy only |
| **Go CLI** | `cli/` | `shrt`, a static command-line client for the API that signs in with an API key. It has its own short [README](cli/README.md) that defers to the [CLI section](#command-line-tool-c) here |

**Production:** https://s.bibektripathy.com, a Vercel "services" project with Neon Postgres and Upstash
Redis. Production runs release **v0.2.4** from `main`. It contains everything in v0.2.3, plus the security and robustness fixes, the link password minimum, the "log out everywhere" wording and session generation (see [Versions and releases](#versions-and-releases)). Release v0.2.3 itself contained everything in v0.2.2, plus the privacy notice (the `/app/privacy` page, its footer and sidebar links, the data-collection hints and the README privacy section). Release v0.2.2 itself contained everything in v0.2.1 (M8: email
verification, password reset, 2FA, API keys and the CLI, abuse reports and the admin queue, structured
logs and metrics, plus Resend email retries with idempotency keys), the README rewrite that documents
every feature, and the `shrt.bibektripathy.com` 308 redirect to `s.bibektripathy.com`. Development
happens on `dev`. See [Versions and releases](#versions-and-releases).

## Test results

<!-- TESTS:START -->
_Last run: 2026-12-16 04:24 UTC_

| Suite | Tests | Passed | Failed | Time | Status |
|---|---|---|---|---|---|
| Backend (pytest) | 1701 | 1699 | 0 | 153.31s | ✅ pass |
| Frontend (vitest) | 423 | 423 | 0 | 14.67s | ✅ pass |
| Redirector (go test) | 55 | 55 | 0 | 0.13s | ✅ pass |
| CLI (go test) | 53 | 53 | 0 | 0.07s | ✅ pass |
<!-- TESTS:END -->

Full report: [results/SUMMARY.md](results/SUMMARY.md) · regenerate with `./scripts/run_tests.sh` (it also rewrites the table above in this file, see [Tests](#tests)) · CI runs the same script on pushes to `main` and `dev` and on pull requests ([`.github/workflows/ci.yml`](.github/workflows/ci.yml), see [Continuous integration](#continuous-integration)).

## Features at a glance

Each item links to its detail section.

**Links and redirects**
- Create a short link for any `http(s)` URL, with an optional custom alias, an expiry of 1–3650 days and a custom domain: [Link fields and limits](#link-fields-and-limits).
- Redirects are `302` with `Cache-Control: no-store`, so every click reaches the server: [Architecture](#architecture).
- Edit the destination, expiry, password and click limit; delete softly (`410 Gone`, code stays reserved): [Editing and deleting](#editing-and-deleting).
- A Redis redirect cache with tombstones and a write rule that avoids stale entries: [Redirect cache](#redirect-cache).
- A Go fast path that answers cached plain links without touching Python: [Performance](#performance), [Go redirector](#go-redirector).

**Analytics and QR codes**
- Per-link click analytics over 7, 30 or 90 days: by day, referrer, `?src=` source, device, browser and OS, with bots counted separately: [Click analytics](#click-analytics).
- QR codes as SVG or PNG; scans are counted as the source `qr`: [QR codes](#qr-codes).

**Bulk and CSV**
- Create up to 100 links per request, each in its own savepoint, and export all your links as CSV: [Bulk creation and CSV export](#bulk-creation-and-csv-export). The web app and the CLI both have a bulk flow.

**Safety**
- Malicious-URL scanning against URLhaus and Google Safe Browsing, at create time and in scheduled rescans (every 6 hours in Docker, daily on Vercel); flagged links answer a "disabled" page: [Malicious-URL scanning](#malicious-url-scanning).
- Password-protected links, click-limited links and one-time links, with link-preview bots handled so they do not burn a use: [Password-protected and limited links](#password-protected-and-limited-links).

**Custom domains**
- Serve short links from your own hostname after a TXT and CNAME check; on Vercel the verified name is attached to the project automatically: [Custom domains](#custom-domains), [Deploy on Vercel](#deploy-on-vercel).

**Accounts and security**
- Register, log in, verify your email, reset or change your password, and sign out all other devices on a password change: [Verification, passwords and 2FA](#verification-passwords-and-2fa-a).
- Two-factor authentication (TOTP) with replay protection and ten single-use recovery codes: [Verification, passwords and 2FA](#verification-passwords-and-2fa-a).
- Email delivery through Resend with retries and idempotency keys, or a console sender for development: [Email](#email-a).
- An overview of the security measures: [Accounts and security](#accounts-and-security).
- A privacy page at `/app/privacy` (also linked from the footer, the sidebar, the shorten form and the home page) that lists what is collected and who receives it: [Privacy and data collected](#privacy-and-data-collected).

**API keys and the CLI**
- Scoped, hashed API keys for scripts (`links:read`, `links:write`, `stats:read`): [API keys](#api-keys-b).
- `shrt`, a command-line client for links, stats, QR codes, bulk and export: [Command-line tool](#command-line-tool-c).

**Abuse reports and moderation**
- A public report form, an admin queue behind 2FA, disable and re-enable with an email to the owner: [Abuse reports and moderation](#abuse-reports-and-moderation-d).

**Observability and limits**
- JSON logs with request IDs and secret redaction, and Prometheus metrics (Docker): [Logs and metrics](#logs-and-metrics-e).
- Sliding-window rate limits with `Retry-After`, shared through Redis: [Rate limiting](#rate-limiting-bf23).

**The web app**
- Dashboard, stats, bulk, domains, settings, admin queue and public report page, with a System, Light or Dark theme and accessibility support: [Using the app](#using-the-app), [Accessibility](#accessibility).

**Running and deploying**
- Local development with SQLite and no extra services, or with Postgres and Redis: [Local development](#local-development).
- Docker Compose (nginx, API, Go redirector, Postgres, Redis): [Deploy](#deploy). Vercel Services with Neon and Upstash: [Deploy on Vercel](#deploy-on-vercel).
- Tests, lint, benchmarks and CI: [Tests](#tests), [Benchmarks](#benchmarks), [Continuous integration](#continuous-integration).
- Every setting: [Configuration](#configuration-backend-env-vars). Process files: [Project docs](#project-docs).

## Table of contents

- [Test results](#test-results)
- [Features at a glance](#features-at-a-glance)
- [Performance](#performance)
- [Architecture](#architecture)
- [API (v1)](#api-v1)
  - [Link fields and limits](#link-fields-and-limits)
  - [Target URL rules](#target-url-rules)
  - [Click analytics](#click-analytics)
  - [QR codes](#qr-codes)
  - [Editing and deleting](#editing-and-deleting)
  - [Redirect cache](#redirect-cache)
  - [Bulk creation and CSV export](#bulk-creation-and-csv-export)
  - [Malicious-URL scanning](#malicious-url-scanning)
  - [Password-protected and limited links](#password-protected-and-limited-links)
  - [Custom domains](#custom-domains)
- [Accounts and security](#accounts-and-security)
  - [Email](#email-a)
  - [Verification, passwords and 2FA](#verification-passwords-and-2fa-a)
  - [API keys](#api-keys-b)
- [Abuse reports and moderation](#abuse-reports-and-moderation-d)
- [Logs and metrics](#logs-and-metrics-e)
- [Rate limiting](#rate-limiting-bf23)
- [Command-line tool](#command-line-tool-c)
- [M8 rollout notes](#m8-rollout-notes)
- [Using the app](#using-the-app)
  - [Accessibility](#accessibility)
- [Local development](#local-development)
  - [Prerequisites](#prerequisites)
  - [Ways to run it](#ways-to-run-it)
  - [Frontend scripts and the Vite dev proxy](#frontend-scripts-and-the-vite-dev-proxy)
  - [Database migrations](#database-migrations)
  - [Tests](#tests)
  - [Lint and format](#lint-and-format)
  - [Benchmarks](#benchmarks)
- [Continuous integration](#continuous-integration)
- [Deploy](#deploy)
  - [Docker Compose details](#docker-compose-details)
  - [Go redirector](#go-redirector)
- [Deploy on Vercel](#deploy-on-vercel)
- [Privacy and data collected](#privacy-and-data-collected)
- [Configuration (backend env vars)](#configuration-backend-env-vars)
  - [Other variables](#other-variables)
- [Project docs](#project-docs)
- [Versions and releases](#versions-and-releases)
- [License](#license)

## Performance

In the Docker deploy, cached redirects are answered by a small **Go redirect service**
(`redirector/`) instead of Python. Both stacks measured on the same machine, one after the
other (4 CPUs shared by the whole stack *and* the load generator; 4 client processes × 16
keep-alive connections, 10 s):

| `GET /{code}` (cached redirect) | req/s | p50 ms | p95 ms | p99 ms | server CPU per redirect | errors |
|---|---|---|---|---|---|---|
| Before: nginx → FastAPI | 1,535 | 32.0 | 104.4 | 170.6 | 1,029 – 1,093 µs (FastAPI alone: 845 – 886 µs) | 0 |
| After: nginx → Go redirector | 1,674 | 23.2 | 114.7 | 196.5 | 448 – 492 µs (redirector + FastAPI: 259 – 289 µs) | 0 |

The req/s barely moves because the **client** is the ceiling on this box: `/healthz`, a
Python endpoint that does nothing, reaches the same ~1,700–1,900 req/s in both runs, and the
Go redirect now hits it too. Measured independently of the client, a redirect costs the app
tier about **3× less CPU** (whole stack about 2× less), and median latency drops by about
30%. Across repeated samples: 1,535–1,617 req/s before, 1,674–1,909 after. These numbers
are lower than the ~4,100 req/s an earlier README reported, which was measured on another,
less loaded machine with 8 client processes. Details, raw tables and per-container CPU:
[results/BENCHMARK.md](results/BENCHMARK.md). Rerun against a running stack with
`backend/.venv/bin/python scripts/bench.py http://localhost:8080 10 4 16 --label after`
(without `--label` it only prints) and `backend/.venv/bin/python scripts/bench_cpu.py <compose-project>`
(Linux only). See [Benchmarks](#benchmarks).

How the hot path stays fast:
- **Go fast path for plain links** (`redirector/`, Docker only). nginx sends every short-code
  path to it. For a `GET` whose Redis cache entry (`l2:{host}:{code}`, see
  [Redirect cache](#redirect-cache)) is a live link with no password, click limit or threat
  flag, it records the click and returns the `302` itself; everything else (cache misses,
  deleted / expired / flagged / disabled / protected / limited links, `POST` unlock, `HEAD`, bad hosts,
  Redis read errors or a Redis read slower than `REDIS_TIMEOUT`, 100 ms by default) is
  reverse-proxied to FastAPI unchanged. If only the click write fails, the `302` is still served
  and that one click is lost (a throttled warning is logged). Details: [Go redirector](#go-redirector).
  Python stays the single source of truth: only it reads the database and writes the cache,
  and it refills an entry on the next miss. The Go code mirrors the Python rules exactly
  (Host normalisation, `?src=` / `Referer` parsing, user-agent buckets, `Location` quoting);
  shared vectors in `testdata/` run against both (`go test` and
  `backend/tests/test_shared_vectors.py`); `reserved_aliases.json` is also checked by the frontend
  tests (vitest). Fast-path responses carry `X-Served-By: redirector`.
- **Redis cache** for code → URL lookups; Postgres is only hit on a cache miss.
- **Buffered click recording:** a redirect only appends a small click event (one Redis `MULTI`: `RPUSH` the event + `HINCRBY` the pending counter; bot clicks get the `RPUSH` only) and returns. A background task drains the buffer every 2s and, in one DB transaction, bulk-inserts the `clicks` analytics rows and bumps each link's `links.clicks` counter once (the drain is a single `MULTI`, so no click is lost or double-counted across workers; flushed on shutdown too). The Go redirector appends to the same buffer in the same format, so the API must run `CLICK_MODE=buffered` (the Docker default; compose sets it). The list is capped: `RPUSH` is followed by `LTRIM` in the same `MULTI`, keeping the newest `CLICK_EVENTS_MAX` events (default 100000; the API and the redirector must use the same value). Events over the cap are dropped and counted, with one throttled warning. `links.clicks` totals stay exact, because they come from the separate `HINCRBY` counters; only the per-click analytics rows of dropped events are lost.
- **Keepalive pools everywhere:** nginx keeps 64 idle connections to each upstream, and the redirector up to 128 to the API. Without them, load testing exhausted ephemeral ports and ~40% of requests returned 502.

## Architecture

```
browser ──► nginx (web)
             ├─ /, /app, /app/*, /assets/*      → static React build (SPA)
             ├─ /api/*, /healthz, /docs, /redoc → FastAPI (api) ──► PostgreSQL (users, links, clicks)
             │                                     ▲    └─────────► Redis (link cache, click buffer)
             │                  not a cache hit:   │                  ▲
             │                  proxied unchanged  │                  │ read the l2: entry,
             └─ /{code} ──────────────────► Go redirector ────────────┘ append the click
                                             (cache hit: answers the 302 itself)
```

- **Routing:** nginx sends every `/[A-Za-z0-9_-]{3,32}` path to the Go redirector as a short code (Vercel: straight to the API); exact locations keep `/healthz`, `/metrics`, `/docs`, `/redoc` and `/openapi.json` on the API (`metrics` is a reserved alias like `docs`; nginx also forwards a valid client `X-Request-ID`, else its own `$request_id`, to the API and the redirector). nginx sets `X-Forwarded-For` to the TCP peer (`$remote_addr`), never appending a client-supplied value, so clients can't choose the IP the per-IP rate limits see; the redirector appends its own peer and the API (uvicorn) takes the leftmost entry. All frontend pages live under `/app/*` (client-side routing with `react-router` v7; `/app` redirects to `/app/dashboard`, `/` is the landing page, unknown pages show a "not found" page; see [Using the app](#using-the-app)). nginx matches `location = /app` and `location ^~ /app/` (not a bare `^~ /app`, which would also catch codes like `/apple`) and serves `index.html` with `Cache-Control: no-cache`. The alias `app` is therefore reserved (case-insensitive), like `api` and `docs`.

- **Backend** (`backend/`): Python (3.14 in the Docker image; `requires-python >=3.13`), FastAPI, SQLAlchemy 2 async, Alembic, Postgres / SQLite, Redis / in-memory LRU cache. `backend/app/main.py` wires the routers together; the link and domain routes are in `routes_links.py`, and auth, account, keys, reports and admin each have their own `routes_*.py` module.
- **Frontend** (`frontend/`): Vite, React 19, TypeScript, plain CSS with its own colour tokens for a light and a dark theme (`frontend/src/index.css`). A System / Light / Dark switch picks the theme; the choice is stored in `localStorage` (see [Using the app](#using-the-app)).
- **Go redirector** (`redirector/`): the Docker-only fast path described under [Performance](#performance) and [Go redirector](#go-redirector).
- **Go CLI** (`cli/`): [`shrt`](#command-line-tool-c).
- Redirects are `302` + `no-store` so browsers don't cache them and every click reaches the server.

## API (v1)

Creating and viewing links requires an account. Sessions are a JWT (HS256, claims `sub`, `iat`, `exp` and `gen`) in the cookie `shrt_session` (httpOnly, `SameSite=Lax`, `Path=/`, `Secure` unless
`COOKIE_SECURE=false`, lifetime `SESSION_DAYS`, 7 by default). The `iat` (issued-at) claim is what
lets a password change or reset sign out every older session: a cookie issued before the user's
last password change is rejected. "Log out everywhere" and enabling 2FA do the same through `users.sessions_valid_after` and `users.session_gen`, which password change and reset also bump (see [Verification, passwords and 2FA](#verification-passwords-and-2fa-a)). **CSRF:** every cookie-authenticated `POST`/`PATCH`/`PUT`/`DELETE`
must send `X-Requested-With: XMLHttpRequest`, otherwise `403`. `GET` requests are never checked.

(M8) The link endpoints (`/api/v1/links…`) also accept an **API key**: `Authorization: Bearer shrt_…`
holding the route's scope (`links:read`, `links:write` or `stats:read`, shown per row below). A key needs
no CSRF header, because nothing attaches it to a request on its own. Everything else (accounts, keys,
domains, admin) is cookie-only and answers `401` to a key. Where email verification is required,
creating links (single or bulk), domains and API keys needs a verified email (`403` "verify your email
address to create links, domains or API keys"); reading, editing and deleting stay open. Details:
[Accounts and security](#accounts-and-security).

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/v1/auth/register` | – | body `{email, password}` (8–128 chars) → `201` user + session cookie · `409` email taken (so this one endpoint does reveal that an address is registered) · `429` |
| `POST` | `/api/v1/auth/login` | – | body `{email, password}` → `200` user + cookie, or `200 {"mfa_required": true}` + a `shrt_mfa` cookie when 2FA is on (see the `login/mfa` row) · `401` "invalid email or password" (same for unknown email) · `429` |
| `POST` | `/api/v1/auth/logout` | none (a cookie is optional) | `204` always, clears the cookie; it needs no session. `403` only when a session cookie is sent without the CSRF header |
| `GET` | `/api/v1/auth/me` | cookie | current user (`id`, `email`, `created_at`, and (M8) the account state `email_verified`, `totp_enabled`, `is_admin`, `verification_required`; register and login keep returning just `id`, `email`, `created_at`) · `401` if not logged in |
| `POST` | `/api/v1/links` | cookie + CSRF, or Bearer `links:write` | body `{url, alias?, expires_in_days?, domain_id?, password?, max_clicks?}` → `201` link owned by you (field rules: [Link fields and limits](#link-fields-and-limits)). `password` 8–128 chars for a new password (stored as an Argon2 hash; links report only `has_password`), `max_clicks` 1–1,000,000. `409` alias taken, `429` over the per-user budget. `422` if the URL is on a threat feed (see [Malicious-URL scanning](#malicious-url-scanning)). `403` if the email is unverified and verification is required. `domain_id` = one of your **verified** custom domains (`404` if not yours, `422` if unverified); omitted = the primary host. Links carry `domain_id`, `domain` (hostname) and `short_url` on that host, plus `has_password`, `max_clicks`, `uses`, `flagged`, `flag_reason`, and (M8) `disabled` / `disabled_reason` (a moderator disabled it; `flagged` stays threat-feed-only) |
| `GET` | `/api/v1/links?limit=20&offset=0` | cookie, or Bearer `links:read` | `{items, total}`: your links, newest first, `limit` ≤ 100 |
| `POST` | `/api/v1/links/bulk` | cookie + CSRF, or Bearer `links:write` | body `{items: [{url, alias?, expires_in_days?, domain_id?, password?, max_clicks?}, …]}` (each item takes the same fields as a create) with 1–100 items (else `422`; `403` if the email is unverified and verification is required) → always `200` `{results: [{index, ok, link?, error?: {status, detail}}], created, failed}` in input order. See below |
| `GET` | `/api/v1/links/export.csv` | cookie, or Bearer `links:read` | CSV download (`Content-Disposition: attachment; filename="links.csv"`, `Cache-Control: no-store`) of all your non-deleted links, oldest first: `short_url, code, domain, url, clicks, created_at, expires_at`. See below |
| `GET` | `/api/v1/links/{code}` | cookie, or Bearer `links:read` | link info and click count; `404` unless you own it. All `/links/{code}…` endpoints take an optional `?domain_id=`; it is required (`409` without it) only if you own the same code on several domains |
| `PATCH` | `/api/v1/links/{code}` | cookie + CSRF, or Bearer `links:write` | body `{url?, expires_at?, password?, max_clicks?}` (at least one; an empty body is `422`) → `200` updated link. Omitted fields stay unchanged; `expires_at: null` = never expires, `password: null` removes the password, `max_clicks: null` removes the limit (`uses` is kept). Same URL checks as create, and a body that includes `url` (even an unchanged one) counts against the same per-user budget as create (`429`), since it costs a threat lookup; edits without `url` are not charged; `expires_at` must be in the future (≤ 3650 days); the code can't change (unknown fields → `422`); `404` unless you own it |
| `DELETE` | `/api/v1/links/{code}` | cookie + CSRF, or Bearer `links:write` | soft delete → `204`; `404` unless you own it. Not rate limited. See below |
| `GET` | `/api/v1/links/{code}/stats?days=7` | cookie, or Bearer `stats:read` | click analytics for the last `days` (7, 30 or 90; other values `422`); `404` unless you own it. See below |
| `GET` | `/api/v1/links/{code}/qr?format=svg&size=256` | cookie, or Bearer `links:read` | QR code of `short_url?src=qr`; `format` `svg` (default, `image/svg+xml`) or `png` (`image/png`), `size` 64–2048 px (default 256); `422` otherwise, `404` unless you own it. `Cache-Control: private, max-age=3600` and `Vary: Cookie, Authorization` |
| `GET` | `/api/v1/domains` | cookie | `{primary: {id, hostname}, items: [...]}`: your custom domains with their DNS records (`txt_name`, `txt_value`, `cname_target`) and `verified` |
| `POST` | `/api/v1/domains` | cookie + CSRF | body `{hostname}` → `201` unverified domain with its verification token · `403` unverified email (where required) · `422` invalid hostname or this service's own host · `409` already registered · `429` (shares the per-user link budget) |
| `POST` | `/api/v1/domains/{id}/verify` | cookie + CSRF | checks DNS → `200` verified domain · `422` with what is missing (on Vercel also the TXT record Vercel itself asks for) · `409` the name is on another Vercel project · `502` Vercel API unreachable or refused · `404` unless you own it. See [Deploy on Vercel](#deploy-on-vercel) |
| `DELETE` | `/api/v1/domains/{id}?delete_links=false` | cookie + CSRF | `204` · `409` while it still has links, unless `delete_links=true` (then its links and their clicks are deleted permanently) |
| `GET` | `/api/v1/domains/allowed?domain=` | public | `200` if the host is the primary host or a verified custom domain, else `404` (for Caddy on-demand TLS) |
| `GET` | `/{code}` | public | `302` to target · `404` unknown (or unknown / unverified host) · `410` expired, deleted or out of uses · `403` "link disabled" page if the link is flagged by a threat feed or disabled by a moderator (the page links to the [report form](#abuse-reports-and-moderation-d)) · password-protected links answer `200` with an unlock form · link-preview bots get a neutral `200` page on max-clicks links (no use spent). Resolved by `Host` header + code. Optional `?src=` tag (e.g. `?src=newsletter`) is recorded as the click's source |
| `POST` | `/{code}` | public | unlock a password-protected link: `application/x-www-form-urlencoded` `password=…` (≤ 4 KB) → `303` + `no-store` to the target (spends a use if the link also has `max_clicks`; keep `?src=` on the URL to tag the click) · `401` wrong password, `400` empty, `429` too many attempts per client network and link, or per link from any client (`Retry-After: 60`), each with the form again · `404` / `410` as for `GET` (`410` also when used up) · `403` flagged by a threat feed or disabled by a moderator · `405` the link has no password · `413` body over 4 KB · `415` other content type. See [Password-protected and limited links](#password-protected-and-limited-links) |
| `GET` | `/api/v1/internal/threats/refresh` | `Authorization: Bearer $CRON_SECRET` | refresh the threat feed and rescan all links (Vercel Cron, daily) → `200` `{feed_rows, scanned, flagged, unflagged, errors, partial}` · `401` wrong or missing token · `404` while `CRON_SECRET` is unset. See [Malicious-URL scanning](#malicious-url-scanning) |
| `GET` | `/healthz` | public | liveness: `200 {"status":"ok"}`. Not rate limited |
| `GET` | `/docs`, `/redoc`, `/openapi.json` (and `/docs/oauth2-redirect`, only when reaching the API directly) | public | FastAPI's interactive docs (Swagger UI, ReDoc), the OpenAPI schema and the Swagger sign-in helper. On a verified custom host they answer `404` |
| `GET` | `/` | public | on a verified custom host only: `302` to `BASE_URL`; anywhere else the API answers `404 {"detail":"not found"}` (the SPA's `/` is served by nginx or Vercel, not by the API). Hidden from the OpenAPI schema |
| `POST` | `/api/v1/auth/login/mfa` | `shrt_mfa` cookie | body `{code}` (6-digit TOTP or recovery code) → `200` user + session cookie · `401` "invalid code" or "login expired, start again" · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/verify-email` | – | body `{token}` → `200 {"verified": true}` · `400` invalid, used or expired link · POST only. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/resend-verification` | cookie + CSRF | `202` always · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/forgot-password` | – | body `{email}` → `202` always (no account probing) · `422` malformed address · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/reset-password` | – | body `{token, password}` → `204`, signs out every session and marks the email verified · `400` invalid, used or expired link. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/change-password` | cookie + CSRF | body `{current_password, new_password}` → `200` user + fresh cookie · `403` wrong current password · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/2fa/setup` | cookie + CSRF | `200` secret, `otpauth_uri`, QR · `409` already on. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/2fa/enable` | cookie + CSRF | body `{code}` → `200` ten recovery codes (shown once) · `400` bad code · `409` · `429`. It also signs out every other session and re-issues this device's cookie. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/sessions/revoke-all` | cookie + CSRF | `204`: signs out every other session ("log out everywhere"), increments the session generation (`users.session_gen`) and re-issues this device's cookie; API keys are not revoked · `401` for an API key · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/auth/2fa/disable` | cookie + CSRF | body `{password, code}` → `204` · `403` wrong password or code · `409` off · `429`. See [Verification, passwords and 2FA](#verification-passwords-and-2fa-a) |
| `POST` | `/api/v1/keys` | cookie + CSRF | body `{name, scopes, expires_in_days?}` → `201` with the key, shown once · `403` unverified email · `409` 25 active keys · `422` · `429`. See [API keys](#api-keys-b) |
| `GET` | `/api/v1/keys` | cookie | `200` your keys (prefix, scopes, dates; never the key) |
| `DELETE` | `/api/v1/keys/{id}` | cookie + CSRF | `204` (idempotent revoke) · `404` unless it is yours |
| `POST` | `/api/v1/reports` | – | body `{short_url, category, details?, reporter_email?, website?}` → `202` for every well-formed request · `422` schema errors only · `429`. See [Abuse reports and moderation](#abuse-reports-and-moderation-d) |
| `GET` | `/api/v1/admin/reports?status=&limit=&cursor=` | admin (cookie + 2FA; no CSRF header, it is a `GET`) | `200` reports grouped by link (`status` defaults to `open`, `limit` 1–100 default 50, `cursor` = the previous page's `next_cursor`) · `403`. See [Abuse reports and moderation](#abuse-reports-and-moderation-d) |
| `GET` | `/api/v1/admin/reports/{host}/{code}` | admin (cookie + 2FA; no CSRF header) | `200` one link's reports · `403` |
| `POST` | `/api/v1/admin/reports/dismiss` | admin (cookie + CSRF + 2FA) | body `{host, code}` → `200 {updated}` · `403` |
| `POST` | `/api/v1/admin/links/{id}/disable` | admin (cookie + CSRF + 2FA) | body `{reason}` → `200` · `404` · `403` |
| `POST` | `/api/v1/admin/links/{id}/enable` | admin (cookie + CSRF + 2FA) | `200` · `404` · `403` |
| `GET` | `/metrics` | Bearer `$METRICS_TOKEN` | Prometheus text · `401` wrong token. Docker only: not registered on Vercel or without `METRICS_TOKEN` (`404`). See [Metrics](#metrics-metrics-docker-only) |

Interactive docs: Swagger UI at `/docs`, ReDoc at `/redoc`, the schema at `/openapi.json`. Errors: `401` not logged in, `403` missing CSRF header, `409` alias/email taken,
`422` invalid input, `429` rate limited. API keys (M8): a revoked, expired, unknown or tampered key is `401`
(one message for all four, plus `WWW-Authenticate: Bearer`), a key without the route's scope is `403`, and
sending a key **and** a session cookie together is `400` ("send either a session cookie or an API key, not
both": it would be ambiguous which identity and rate budget apply). `403` also means "verify your email
address to create links, domains or API keys" when verification is required, or an admin-only route. Free-text
fields (API key names, report URLs and details, admin dismiss / disable fields) containing a NUL byte (`\x00`) are a `422`: PostgreSQL text columns refuse it, so it is rejected
up front instead of surfacing as a `500`. Emails are stored stripped and lower-cased; passwords are hashed
with Argon2. Links created before accounts existed (v0.1) have no owner: they still redirect, but no one can
view or manage them. Login and register are rate-limited per IP **and** per email. Every API `429` carries a `Retry-After` header (whole seconds: the limiter's window, 60 for most limits, 3600 for the email and report limits).

### Link fields and limits

| Field | Rule |
|---|---|
| `url` | Required. An absolute `http` or `https` URL with a host, at most `MAX_URL_LENGTH` (2048) characters, otherwise `422`. A URL on this service's own host or on any verified custom domain is refused with `422` (it would redirect in a loop). Local, private and userinfo targets are refused too, see [Target URL rules](#target-url-rules). Threat-feed matches are `422` too (see [Malicious-URL scanning](#malicious-url-scanning)) |
| `alias` | Optional, 3–32 characters from `A-Z a-z 0-9 _ -`; an empty string means "no alias". The reserved words `api`, `app`, `docs`, `redoc`, `openapi.json`, `healthz`, `assets`, `static`, `favicon.ico` and `metrics` (case-insensitive) are `422 alias is reserved`: they collide with service paths. A taken alias is `409`, and a deleted link keeps its code reserved. Without an alias the code is `CODE_LENGTH` (7) random base62 characters, with five attempts before a `503` |
| `expires_in_days` | Optional whole number, 1–3650 (about ten years), on create and bulk. `PATCH` takes an absolute `expires_at` instead (in the future, at most 3650 days ahead) |
| `domain_id` | Optional: one of your **verified** custom domains. Omitted means the primary host |
| `password` | Optional, 8–128 characters for a new password (links made before the minimum rose to 8 may have 4–7 and still unlock) |
| `max_clicks` | Optional, 1–1,000,000 |
| bulk | 1–100 items per request, each with the fields above |

The code is the same everywhere: the alias rule is also what a short-code path must match
(`^[A-Za-z0-9_-]{3,32}$`) for nginx to route it to the redirector, and anything else on the short
host answers `404`.

### Target URL rules

Create, bulk and `PATCH` (when the body has a `url`) check the target with one function, `service.validate_url`. The Bulk page's preview applies the same rules in `frontend/src/bulk.ts`, and `testdata/target_url_vectors.json` runs against both (see [Tests](#tests)). A refused URL is `422`; in a bulk request only that item fails.

- **Userinfo** is refused: any `user:pass@` part, and any `@` or `\` in the authority (browsers read `\` as `/`, so `https://paypal.com@evil.example` shows one host and goes to another). Message: `url must not contain a username or password`.
- **Local and private targets** are refused: `localhost`, `*.localhost`, and an IP that is loopback, private, link-local or unspecified. IPv4 hosts are read the way browsers read them, so `2130706433`, `0x7f.1`, `0177.0.0.1` and `127.1` all count as `127.0.0.1`. IPv4-mapped and IPv4-embedding IPv6 (`::ffff:0:0/96`, `::/96`, `64:ff9b::/96`) are classified by the embedded IPv4. Invisible characters (soft hyphen, zero-width space and joiner, word joiner, variation selectors, BOM) are dropped from the host before the check, as browsers do, so `local` followed by a soft hyphen and `host` is `localhost`. Message: `url must not point to a local or private address`.
- **Malformed hosts**, such as an unterminated or invalid bracketed address (`http://[::1`), are `422` `url must be an absolute http(s) URL`, not a `500`.

One explicit range table (`LOCAL_V4`, `LOCAL_V6` and `EMBEDS_V4` in `service.py`, mirrored in `bulk.ts`) defines the refused networks. Not refused: CGNAT `100.64.0.0/10`, Teredo `2001::/32`, and DNS names that resolve to a local address (there are no DNS lookups, so a name that points at `127.0.0.1` still passes). The rule is not retroactive: links created before it keep redirecting.

### Click analytics

Every redirect is stored as a `clicks` row: time, referrer **host** (e.g. `t.co`, from the `Referer`
header), `?src=` tag (letters, digits, `.`, `_`, `-`; lower-cased; max 64), and the user agent reduced by a
small built-in parser (`backend/app/useragent.py`) to a device (`desktop`, `mobile`, `tablet`, `bot`, or
`other` for non-browser clients like curl), browser and OS. No IP address, full user agent, country or
visitor id is stored. Crawlers and link-preview fetchers (Googlebot, Slackbot, Twitterbot,
facebookexternalhit, WhatsApp, headless Chrome, …) are recorded as `bot` but never added to the click
count. Rows are written by the background flusher, so stats lag redirects by up to `CLICK_FLUSH_SECONDS`. The Redis buffer holds at most `CLICK_EVENTS_MAX` events; if the flusher falls behind past that, the oldest per-click events are dropped. The `links.clicks` totals stay exact, but per-click analytics can miss them.

`GET /api/v1/links/{code}/stats?days=30` (UTC days, today included):

```json
{"code": "abc1234", "days": 30, "total": 42, "bots": 3,
 "by_day": [{"date": "2026-11-03", "count": 0}, …, {"date": "2026-12-02", "count": 7}],
 "referrers": [{"name": "direct", "count": 30}, {"name": "t.co", "count": 12}],
 "devices": [...], "browsers": [...], "os": [...], "sources": [{"name": "qr", "count": 5}]}
```

`by_day` has one entry per day (zero-filled). Breakdowns are the top 10, most clicks first, computed with
SQL `GROUP BY` (SQLite and PostgreSQL); a missing referrer counts as `direct`, untagged clicks are left out
of `sources`. Bots are excluded from every figure except `bots`. `links.clicks` stays the all-time counter.

### QR codes

`GET /api/v1/links/{code}/qr` renders a QR code with [segno](https://segno.readthedocs.io/) (pure Python,
error correction M, 4-module quiet zone). It encodes `<short_url>?src=qr`, so scans show up as the source
`qr` in the stats. `size` is the wanted width in pixels; the image uses the largest whole number of pixels
per module that fits (so it can be slightly smaller). It needs your session cookie, so the response is
`Cache-Control: private, max-age=3600` with `Vary: Cookie, Authorization` (browser cache only, never
shared proxies, and a different user or key never gets another user's cached image).

### Editing and deleting

Both `PATCH` and `DELETE` write the link's new state to the redirect cache after the commit (a
tombstone for a delete; see [Redirect cache](#redirect-cache) for why this is a write and not a key
deletion), so the change applies to the very next redirect (with Redis across all workers; the
in-process cache only covers the worker that handled the request, other workers catch up within
`CACHE_TTL_SECONDS`). Deleting is a soft delete
(`links.deleted_at`): the link disappears from the list, info, stats and QR endpoints (`404`), its
redirect answers `410 Gone` (the redirect caches a tombstone, so cached hits are `410` too), and the code
stays reserved, so creating a link with that alias returns `409`.

### Redirect cache

Each `l2:{host}:{code}` value is a JSON object `{"u": url, "e": expiry as epoch seconds or null,
"id": link id, "f": flagged, "p": password protected, "m": max-clicks limited}` (`u: null` is a
tombstone for a deleted link → `410`). The flags let a redirect, or the Go redirector, tell a
plain link (answerable from the cache alone) from one that needs the database or a form.
Releases before M7 stored a 3-element list under `l:`; the new format uses a new prefix so the
two versions never read each other's values while they share Redis during a deploy (or with a
preview). Changes made by new code also drop the `l:` key, so old code sees them too.

Two kinds of writes, because of a race. A redirect that misses the cache reads the link from
the database and then caches it, and an edit (a new password, a click limit, a delete, a
threat flag) can commit in between. If the redirect then wrote its copy with a plain `SET`, it
would put the pre-edit entry back and serve it until the TTL. So a cache miss only fills an
**empty** key (`SET NX`), and every change **writes the link's new state** after its commit
instead of deleting the key (a tombstone for a delete). Whichever finishes last, the edit's
entry stays. The one visit already in flight may still get the old answer, as if it had
arrived a moment earlier. Deleting a custom domain still drops its keys by prefix, so in that
rare race one former link can live on until the TTL; it is the owner's own target, and on
Vercel the domain is detached anyway.

In code, every write after a change goes through `resolve.cache_link` (a `set`); a cache miss fills
the key with an `add` in `resolve.py`'s lookup. Two places delete keys instead: the threat rescan, only when its own
write fails, and deleting a custom domain, which drops its keys by prefix.

**Several instances without Redis.** The in-process cache (no `REDIS_URL`) is per process. An edit or delete only updates the instance that handled it, so the others would keep the old entry for the whole TTL: a deleted link would keep redirecting, and a password added to a plain link could be bypassed. So when there is no Redis and the process may not be alone (`VERCEL` is set, or `WORKERS` is above 1), the in-process cache uses `MEMORY_CACHE_TTL_MULTI_SECONDS` (default 5 s) instead of `CACHE_TTL_SECONDS`, and the API logs one startup WARNING that the rate limits are per instance too. The window is then at most 5 seconds. Single-process development, the tests and every deployment with Redis keep `CACHE_TTL_SECONDS`. Production has Upstash Redis and is not affected; the dev Vercel project has no Redis and is.

### Bulk creation and CSV export

`POST /api/v1/links/bulk` runs the single-create logic (validation, domain ownership/verification,
loop check, alias conflicts) for each item. Each insert runs in its own **SAVEPOINT**
(`session.begin_nested()`), so a failing item only undoes itself; the batch is committed once at the
end. Each result carries the status the single endpoint would have returned (`422` invalid item,
`404`/`422` bad `domain_id`, `409` alias taken, including an alias repeated earlier in the same batch
or held by a deleted link).

**Rate limit:** every item that passes schema validation costs one unit of the same per-user budget as
`POST /api/v1/links` (`RATE_LIMIT_PER_MINUTE`, default 30). The batch's one threat lookup (see
[Malicious-URL scanning](#malicious-url-scanning)) happens after that, for the accepted items only,
so a rate-limited request never spends Safe Browsing quota. The batch is never rejected as a whole: once
the budget runs out, that item and every later valid item get `{status: 429, detail: "rate limit
exceeded"}` and the earlier items are still created, so a client can resubmit just the `429` rows a
minute later. Items rejected by schema validation (`422`) are free, as they are for the single endpoint. The URL rules of [Target URL rules](#target-url-rules) apply per item: a userinfo or local target is a per-row `422`, and the batch still creates the rest.

On SQLite, pysqlite/aiosqlite start transactions lazily, which breaks savepoints; `app/db.py` applies
SQLAlchemy's documented fix (driver autocommit off, explicit `BEGIN` on the engine's `begin` event).

`GET /api/v1/links/export.csv` streams your links (keyset pages of 500, its own DB session) through the
`csv` module, so commas, quotes and newlines are quoted properly. Cells starting with `=`, `+`, `-`, `@`,
tab or CR are prefixed with `'` so spreadsheet apps don't run them as formulas (an alias like `-cmd`
exports as `'-cmd`). Both routes are declared before `/links/{code}` so they aren't taken for codes.

### Malicious-URL scanning

<!-- M7 feature A owns this section -->
Target URLs are checked against two threat sources (`backend/app/threats.py` for the app side,
`backend/app/threat_feeds.py` for HTTP and parsing):

- **Create / edit / bulk:** a flagged URL is refused with `422`, and the detail names the
  source and the threat, e.g. `url is flagged as malicious by URLhaus (malware_download)`.
  Bulk scans all its URLs in **one** batched lookup before the loop; only the flagged items
  fail, and the others are created.
- **Rescans** re-check every live link (not deleted, not expired) after each feed refresh,
  so links whose target turns malicious *later* get flagged (`flagged_at`, `flag_reason`).
- **Redirect to a flagged link:** `403` "Link disabled" page (CSP `default-src 'none'`,
  `no-store`), naming the source (e.g. "reported as malicious by URLhaus") but never the
  target URL, as a link or as text. The flag wins over a password. The dashboard and stats
  page show a red **Flagged** badge with the reason (tooltip and screen-reader text).

**URLhaus (abuse.ch).** Since mid-2025 abuse.ch requires a free Auth-Key for everything; the old
keyless downloads (e.g. `https://urlhaus.abuse.ch/downloads/text_online/`) now answer `410 Gone`.
File exports are served from `https://urlhaus-api.abuse.ch/v2/files/exports/<AUTH_KEY>/<file>`,
with the key **in the path** (the `Auth-Key` header belongs to the v1 query API; we send it as
well, which is harmless). The plain-text list is reported as `urls_recent.txt` (the last 30
days), but the exact file list is only visible after logging in, so the URL is configurable
(`URLHAUS_FEED_URL`, `{auth_key}` is substituted). Without `URLHAUS_AUTH_KEY` the refresh is
skipped (one warning per process), never an error.
- The list (one URL per line, `#` comments, blank lines, CRLF and junk lines tolerated) is
  stored as the sha256 of each **normalized** URL in `threat_urls` (source `urlhaus`, threat
  `malware_download`: the text list has no threat column, and URLhaus collects malware
  distribution sites). A check is one indexed `IN (…)` lookup in our own database, with no
  third-party call per link. Duplicates within the feed are merged (`url_hash` is unique).
- The refresh replaces the URLhaus rows in **one transaction** (DELETE + chunked INSERT). With
  Postgres MVCC a concurrent lookup sees the whole old list or the whole new one, never an
  empty table. If the download fails (or returns no URLs at all), the previous rows stay.
- The download is streamed, capped at 50 MB (after gzip decoding) and given 90 s in total. Redirects are followed
  by hand, at most 3, **https only** (the key is in the path), and the `Auth-Key` header is
  dropped once a redirect leaves the original host (httpx strips only `Authorization` itself).

**Normalization** (`normalize_url`, used on both the feed and our links): lowercase scheme and
host, IDN host → punycode, drop the default port (`:80` http, `:443` https; others kept), drop
one trailing dot on the host, drop userinfo (same resource, and keeping it would let
`http://x@evil/…` dodge the list), drop the `#fragment`, empty path → `/`. Path and query are
kept byte for byte: no percent-decoding, no `..` resolution, no parameter sorting, because
those can change what a server returns. So matching is exact per URL: a re-encoded path
misses the list (Safe Browsing canonicalizes more thoroughly on its side).

**Google Safe Browsing**, only when `SAFE_BROWSING_API_KEY` is set: the v4 Lookup API
(`POST https://safebrowsing.googleapis.com/v4/threatMatches:find`, threat types `MALWARE`,
`SOCIAL_ENGINEERING`, `UNWANTED_SOFTWARE`, `POTENTIALLY_HARMFUL_APPLICATION`, any platform),
at most 500 URLs per request. v4 is still in production with no announced sunset (Google
promises at least a year's notice). v5 is built around hash prefixes for privacy-preserving
clients, so v4 Lookup is the simple server-side choice. **Safe Browsing is for non-commercial
use only**; commercial deployments should use Google's Web Risk API instead. The key goes in
the `X-Goog-Api-Key` header, not `?key=`, so it never shows up in a URL or a log. We send the
*normalized* URL: Google canonicalizes anyway, duplicates collapse, and users' credentials
and fragments never leave the server. Google echoes each matched URL exactly as sent, so
matches map back to the inputs by string equality. URLs already flagged by URLhaus aren't
sent (saves quota).

**Fail open.** Any source error (feed or API down, `5xx`, timeout, invalid JSON, a database
error in the lookup) is logged and the URL is treated as clean. The trade-off: link creation
never depends on abuse.ch or Google being up, but a malicious URL can get through while a
source is down. It is caught by the next rescan, which flags it, and from then on its
redirect serves the "link disabled" page.

**Rescans** (`refresh_and_rescan`): refresh the feed, then walk all live links in keyset pages
of 500 (one Safe Browsing request per page). Flags **mirror the sources as of this scan**:
newly matching links are flagged, links that no longer match are unflagged (URLhaus only
lists *recent* URLs, so old entries age out). A source that **failed during this run never
unflags** links whose `flag_reason` names it: failing open means "unknown", not "clean". A
failed feed download counts as a failed URLhaus run. Writes are compare-and-set
(`UPDATE … WHERE id = :id AND url = :url_seen AND deleted_at IS NULL`), so an owner's
concurrent edit always wins. The cache entry of every changed link is rewritten with the
link's new state **after the commit** (a `set` of the re-read row; a plain delete is only the
fallback if that fails). With Redis this reaches every worker and the Go redirector; the in-memory
cache of other workers catches up within `CACHE_TTL_SECONDS`. After 240 s the rescan stops starting new
pages and reports `partial: true` (a Vercel function is killed at its max duration, 300 s by
default with Fluid compute); flags written so far are already committed. Summary:
`{"feed_rows": 41234, "scanned": 812, "flagged": 1, "unflagged": 0, "errors": [], "partial": false}`.

**Scheduling.**
- **Docker:** each of the API workers runs a background loop (first run 20 s after startup).
  Every 5 minutes each worker tries `SET threats:refresh:lock 1 NX EX <THREAT_REFRESH_HOURS
  in seconds>`. The key is never released, so its TTL *is* the schedule: exactly one worker
  runs per interval, and a restart doesn't trigger an extra run. Without Redis (dev, one
  process) the loop simply runs once per interval. Errors are logged; the loop never dies.
  `THREAT_REFRESH_HOURS=0` (or negative) turns it off.
- **Vercel:** no process lives between requests, so a daily **Vercel Cron Job** (`crons` in
  `vercel.json`, `0 4 * * *` UTC) calls `GET /api/v1/internal/threats/refresh` on the
  production deployment (never on previews). Vercel sends
  `Authorization: Bearer $CRON_SECRET`; the endpoint answers `404` while `CRON_SECRET` is unset
  (indistinguishable from an unknown route), `401` for a wrong token (constant-time
  `hmac.compare_digest` on bytes), else runs the rescan and returns the summary. It is under
  `/api`, so custom domains can't reach it. A cron is an ordinary request to the path, so the
  top-level rewrite `/api/(.*)` routes it to the backend service (a test checks this). Hobby
  allows only daily crons, which fire somewhere within the scheduled hour.
- **`crons` vs `schedules`:** Vercel now documents Cron Jobs as part of its newer
  **Schedules** product, with a migration guide (`"schedules": {"name": {"schedule": …,
  "path": …, "requestMethod": "GET"}}`; path schedules default to `POST`). We stay on `crons`
  because it is the established key of `vercel.json` and the Build Output API, while Schedules
  is still marked beta (`vercel schedules` CLI, `schedule/v1beta` triggers). The project
  already depends on one beta feature (Services), and a path cron needs nothing
  service-specific. Migrating later is a small change: replace the `crons` entry with a
  `schedules` entry in the same commit, so the job doesn't run twice.

**Secrets never reach logs or responses.** Keys are `SecretStr` and only unwrapped at the point
of use. httpx logs every request URL at INFO (which would include the URLhaus key), so its
logger is raised to WARNING. Errors are logged as our own message, an HTTP status or an
exception *type*, never `str(exc)` of an httpx error or its traceback (they contain the
URL), and the rescan's `errors` list follows the same rule. Tests assert that the keys never
appear in captured logs or in the summary.

### Password-protected and limited links

A link can have a **password** (visitors must unlock it) and/or a **click limit** (`max_clicks`:
it redirects at most that many times, then answers `410`; `1` makes a one-time link). Both are set on
create or with `PATCH` (`null` removes either), from **More options** in the create bar or the **Edit**
dialog (keep / change / remove a password; empty max clicks = unlimited). The dashboard and stats page
show a lock badge and "3/5 uses" (red once used up). All of it lives in `backend/app/protect.py`.

**Order on `GET /{code}`** (`redirect.py`): unknown `404`, deleted/expired `410` → flagged or moderator-disabled `403` (even
with the right password: the target itself is the danger) → password → limit → plain `302`. The
cache entry only says *that* a link is protected (`p`) or limited (`m`); the hash and the remaining
uses are only in the database, so these links are never answered from the cache alone (the Go
redirector proxies them to Python).

**Unlock form.** A password link answers `GET` with a small self-contained page (`200`, inline CSS,
no JavaScript) whose form posts back to the same URL; a valid `?src=` is kept in the form's action,
so the click recorded at unlock still has its source. Like every page served on short-link hosts
(`pages.py`) it is sent with `Cache-Control: no-store`, `X-Robots-Tag: noindex`,
`Referrer-Policy: no-referrer` and the CSP `default-src 'none'; style-src 'unsafe-inline';
frame-ancestors 'none'; base-uri 'none'`, and every interpolated value is HTML-escaped. There is
deliberately no `form-action 'self'`: Chrome applies it to the redirect after the submit, which
would block the `303` to the (external) target. A `GET` spends nothing: no use, no click.

**`POST /{code}`** (the unlock), in this order:
1. Body: only `application/x-www-form-urlencoded` (`415`), parsed with `urllib.parse.parse_qs`
   (no `python-multipart` dependency for one field). At most 4 KB (`413`): a larger
   `Content-Length` is refused before reading, and the body stream is counted as it arrives and
   abandoned at the cap, so a chunked or lying request can't make the server buffer more.
2. The link is resolved exactly like `GET` (`404` / `410`); flagged or disabled → `403`; no password → `405`
   with `Allow: GET` (`POST` only means "unlock"; `GET` stays the one way into other links).
3. An empty password re-renders the form with `400`, without charging the rate limit or running
   Argon2 (it can never be right: no link has an empty password). Passwords set since the minimum rose to 8 are 8–128 characters; older links may have 4–7 and unlock as before.
4. **Rate limit** per (client network, link) on the login limiter's budget (`LOGIN_RATE_LIMIT_PER_MINUTE`,
   default 10): charged *before* verifying, so every guess counts and the next attempt in that
   minute is `429` (form + `Retry-After: 60`) even with the right password. A second, **global per-link** bucket, `unlock:link:{id}`, is charged too, on its own limiter with `UNLOCK_LINK_RATE_LIMIT_PER_MINUTE` (default 30). Both buckets are always charged (no short-circuit). When either refuses, the same `429` page is returned, with `Retry-After` from the limiter that refused. The client network is
   the IPv4 address, or the IPv6 **/64**: one customer or cloud VM usually gets a whole /64 and
   could otherwise use a fresh address per guess. Per link, so one attacker can't lock everyone
   out of a link (a per-link global cap would allow exactly that); the price is that many
   networks get many guesses. Every guess also costs an Argon2 hash on the server. A link
   password is a light gate for sharing: use a long one for anything sensitive.
5. The row is read from the database (the cache never holds the hash), in its own short session
   that is closed before the slow Argon2 check. If it disagrees with the cached entry (deleted,
   flagged, expired or no password any more), the entry is refreshed from the database and the visitor is sent back to
   `GET /{code}` (`303`), which re-resolves from the database: nothing is ever unlocked from a
   state the database no longer has.
6. Argon2 verify: wrong → the form again with `401`. Right → for a limited link, spend one use now
   (below; `410` if none is left), record the click, then `303` (the browser follows with a
   `GET`, never re-sending the password) with `no-store`. Nothing is remembered: the next visit
   asks again. The target URL comes from the database row, never from the cache.

**Trade-off of the per-link bucket.** Anyone can lock a link's real visitors out of unlocking for a minute: 30 attempts from any addresses make the link answer `429` to everyone, and a correct password is refused while that minute's bucket is spent. This is deliberate and pinned by a test. Correct passwords also count against the budget. At 4 characters a password still allowed about 43,000 guesses a day through this budget (30 a minute). The minimum for new passwords is therefore 8 (decided, see CURRENT_PLAN); links created with 4–7 characters before that keep unlocking as before.

**Spending a use** is one atomic statement, the first of its own transaction, committed at once:

```sql
UPDATE links SET uses = uses + 1
WHERE id = :id AND deleted_at IS NULL AND max_clicks IS NOT NULL AND uses < max_clicks
RETURNING url
```

No row → `410` "this link has reached its click limit". Check and increment can't be separated, so
concurrent visitors never overshoot: on PostgreSQL the row lock serialises the updates and a waiting
one re-checks `uses < max_clicks` against the committed row; SQLite has one writer at a time. The
`UPDATE` must come first: with SQLite's explicit (deferred) `BEGIN` (`db.py`), a `SELECT` first
takes a shared lock, and two transactions upgrading to a write lock deadlock, which SQLite resolves
by failing one with `database is locked`. Measured (one run each) with 20 concurrent visits of a
one-time link, as the test suite does: this statement lets exactly 1 through on SQLite and PostgreSQL 16;
a read-then-write version let 19 (SQLite) / 20 (PostgreSQL) through, and `SELECT`-then-`UPDATE` in
one transaction let 13 through on PostgreSQL and failed 14 of 20 with `database is locked` on
SQLite. The use is spent before the response is sent, so a client that disconnects loses it:
never more than `max_clicks` redirects is the guarantee; one fewer is the safe direction.

**Link-preview bots** (Slackbot, WhatsApp, facebookexternalhit, Twitterbot, …, the same
`useragent.py` rule the stats use) get a neutral `200` page for a limited link: no target URL, no
redirect, no use spent and no click recorded (a click means "a redirect was served"). Otherwise
pasting a one-time link into a chat would burn it while unfurling. For a password link, bots get
the form like everyone else (they can't unlock, so they can't spend anything).

**Edits.** `uses` is never reset. Lowering `max_clicks` to `uses` or below simply exhausts the link
(`410`); raising it gives exactly the difference; removing it (`null`) makes a plain link and keeps
`uses`. Edits write the new state to the cache, so the next visit sees them (see
[Redirect cache](#redirect-cache)). An exhausted link stays cached as limited (never as plain):
every visit costs one `UPDATE` by primary key that matches no row. That `UPDATE` also requires the
link to be unflagged, unexpired and (outside the unlock) without a password, so a stale cache
entry fails closed with `410` instead of redirecting.

**Limitations.** Clicks recorded at unlock have referrer `direct` (the form page sends no
`Referer`, and the original one isn't carried through the form). With the in-process cache (no
Redis), another worker may serve a stale entry for up to `CACHE_TTL_SECONDS`: a removed limit can
still answer `410` there (the unlock re-reads the row, see step 5).

### Custom domains

Users can serve their short links from their own hostname (e.g. `go.example.com/promo`).

1. `POST /api/v1/domains {"hostname": "go.example.com"}`. The hostname is lower-cased (IDN → punycode);
   schemes, ports, paths, IP addresses, single-label names and the service's own host are rejected.
2. Create two DNS records (values from the response):
   - `TXT  _shrt-verify.go.example.com  "shrt-…token…"` (proves you control the domain)
   - `CNAME go.example.com  <cname_target>` (the service host: `CUSTOM_DOMAIN_TARGET`, default the
     `BASE_URL` host). Apex domains that can't have a CNAME may use A/AAAA records instead; they must
     share an address with the target host.
3. `POST /api/v1/domains/{id}/verify` looks both up with dnspython (the resolver is injectable, tests use
   a fake). Until verified, the hostname serves nothing.
4. Create links with `domain_id`. A code is unique **per domain** (`UNIQUE (domain_id, code)`), so the same
   alias may exist on the primary host and on a custom domain.

**Host-based redirects.** `GET /{code}` looks the link up by the request's `Host` (port and trailing dot
ignored) plus the code: the primary host (from `BASE_URL`) or a verified custom domain; any other host →
`404`. Cache keys are `host:code` (Redis `l2:host:code`, see [Redirect cache](#redirect-cache)), so hosts never share entries; edits and deletes
rewrite the link's own host key (new state or tombstone), deleting a domain drops all of its keys by prefix. Buffered clicks are keyed by
link id.

**What a custom host answers.** (Any registered custom domain, verified or not, gets the same 404s for service paths.) Short codes (`GET /{code}` and the `POST /{code}` unlock),
`/` (a `302` to `BASE_URL`), and `/healthz` and `/metrics` where those exist. These return `404`:
`/api` and everything under it, `/app` and everything under it, `/docs`, `/redoc` and
`/openapi.json` (the match is exact on the path segment, so a code such as `/apple` still works).
Unknown hosts, e.g. an internal name used by a proxy, are not blocked and still reach the API. The redirect-loop check rejects target URLs on the primary host or
any verified custom domain.

**The primary domain** is the `domains` row with no owner. Migration `0005` seeds it from `BASE_URL` as
seen at migration time (fallback `localhost`) and assigns every existing link to it; at every startup the
app reconciles that row with the current `BASE_URL` (renaming it if `BASE_URL` changed, so existing links
follow), and refuses to start if the new host is registered as someone's custom domain. Downgrading below
`0005` is refused while links on custom domains exist.

**TLS.** With Caddy in front, use on-demand TLS and ask the API before issuing a certificate:
`on_demand_tls { ask http://api:8000/api/v1/domains/allowed }`, and route custom hosts straight to the
API (all their paths are redirects).

## Accounts and security

**Security at a glance** (each point links to the details):

- **Passwords and sessions:** Argon2 hashes; the session is an httpOnly JWT cookie, and a password change or reset signs out every other device, and **Log out everywhere** does so on demand, without revoking API keys ([sessions](#verification-passwords-and-2fa-a)).
- **One-time tokens:** verify and reset tokens are random, stored only as a SHA-256 hash, single use and short-lived; the SPA removes them from the address bar after reading them ([tokens](#verification-passwords-and-2fa-a)).
- **2FA:** TOTP with a replay guard, ASCII-digit codes only, ten single-use recovery codes, and a signed short-lived cookie between the two login steps ([2FA](#verification-passwords-and-2fa-a)).
- **API keys:** hashed, only a prefix is shown afterwards, scoped, usable on the link endpoints only and managed with the browser session only ([API keys](#api-keys-b)).
- **CSRF:** a custom header on every cookie-authenticated mutation; Bearer keys need none (below).
- **Admin rights:** decided live from the current `ADMIN_EMAILS`, plus a verified email and 2FA (below).
- **Abuse reports:** no raw IPs stored, details never logged ([reports](#abuse-reports-and-moderation-d)).
- **Logs:** secrets are redacted and SQL parameters are hidden ([logs](#what-is-never-logged), below).
- **Rate limits:** every `429` carries `Retry-After` ([rate limiting](#rate-limiting-bf23)). **Input:** NUL bytes in free text are a `422`.
- **CLI:** warns before sending a key over plain `http` to a non-loopback host ([CLI](#command-line-tool-c)).

(M8) One module answers "who is calling and what may they do": `backend/app/access.py`.
Every route asks it for a `Principal` (the user, plus the API key when one was used):

| Dependency | Accepts | Used by |
|---|---|---|
| `RequireUser` | session cookie only (never reads `Authorization`) | account, keys, domains, admin routes |
| `RequireVerifiedUser` | cookie + the email-verification policy | creating domains and API keys |
| `require_link_scope(scope, verified=)` | cookie, and (with API keys) a Bearer key holding the scope | the link endpoints (`links:read`, `links:write`, `stats:read`) |

The session cookie is protected against CSRF by the custom header on every mutating method;
an API key has no ambient credential to forge, so it needs no header, but it can only reach
the link endpoints. A session issued before the user's last password change or reset is
rejected (`users.password_changed_at` against the JWT `iat`, compared at second resolution so
the cookie re-issued by the change itself survives). One `SECRET_KEY` feeds several purposes
through HKDF (`backend/app/crypto.py`): TOTP secrets at rest, the 2FA-pending cookie and the
report IP hash each get their own derived key, so a leak or misuse of one is not the others.

Admin rights come from the CURRENT `ADMIN_EMAILS`, decided on every request (`admins.is_admin`):
the address (case-insensitive) must be listed and, where email verification is required, verified;
the admin area additionally requires two-factor authentication on the admin's own account. Removing
an address revokes access on the very next request. Nothing is synced into `users.is_admin` any
more (a cold start writes nothing to `users`; the column is legacy and never trusted), because
preview and production share one database and may have different `ADMIN_EMAILS`. **Set
`ADMIN_EMAILS` the same in Preview and Production**, or the SPA's admin link and the API will
differ between them.

The free-text fields that reach the database without another strict format check (API key names,
report URLs and details, the admin dismiss / disable fields) are checked for NUL bytes and
answered with a `422`: PostgreSQL text columns refuse `\x00` (the driver raises, i.e. a `500`), SQLite
accepts it, so the check keeps both databases behaving the same.

Database errors are not allowed to leak bound values into logs: the engine is created with
`hide_parameters=True` (SQLAlchemy would otherwise append `[parameters: (...)]`, i.e. emails and
hashes), and the log scrubber also drops any `[parameters: ...]` section.

### Email (A)

Mail goes through one small interface, `backend/app/email.py`:

- **`ResendSender`** POSTs to the Resend HTTP API with the app's shared `httpx` client. It is
  used only when both `RESEND_API_KEY` and `EMAIL_FROM` are set.
- **`ConsoleSender`** is the fallback (dev, tests, Docker without a key). It logs one line per
  message (kind, recipient domain, subject) and **never the body**, because bodies hold working
  verify and reset links. `LOG_EMAIL_BODIES=true` (local development only) logs them.
- Every send runs **after the response** (`BackgroundTasks`), and a failure is logged with the
  exception type only, then swallowed. A mail outage therefore never changes a response, and
  the response time never depends on whether a mail was sent (no account probing).
- **Delivery and retries (`ResendSender`).** Up to **3 attempts** per email. Every email gets one
  `Idempotency-Key` header, `<kind>/<uuid4>`, generated once per email and reused on every retry
  with an identical body. Resend keeps keys for 24 hours, so a retry after a timeout cannot
  deliver the email twice.
  - **Retried:** network errors and timeouts; `429 rate_limit_exceeded` (waits for `retry-after`);
    `409 concurrent_idempotent_requests`; `500`, `502`, `503`, `504`.
  - **Not retried:** `429 daily_quota_exceeded` / `monthly_quota_exceeded`; `409
    invalid_idempotent_request`; `400`, `401`, `403`, `404`, `405`, `422`.
  - **Delay:** `retry-after` when Resend sends it; otherwise exponential backoff with jitter from
    0.5 s (0.25–0.5 s, then 0.5–1 s). Every delay is capped at 5 s. If `retry-after` asks for
    more than 5 s, the sender gives up instead of waiting.
  - **Worst case per email:** roughly 40 s: 3 × `HTTP_TIMEOUT_SECONDS` (10 s by default) plus at
    most 2 × 5 s of waiting. `HTTP_TIMEOUT_SECONDS` applies per phase of a request (connect, write,
    read, pool), so it is not a hard bound. All of it runs after the response
    (`send_in_background`), so users never wait on it. The work still runs inside the same Vercel
    function invocation, so the backend function's maximum duration (the Vercel default for FastAPI
    on Fluid compute, or a `maxDuration` set in `vercel.json`) must allow about 40 s. If the
    platform stops the function mid-retry, that email is lost without a log line.
  - **Logs and metrics:** each retry logs one WARNING on `shrt.email`:
    `email send retry kind=<kind> attempt=<n>/3 reason=<status or exception type> delay=<s>s`. It
    never contains the address, body, key or response. The final failure is logged once as before
    (`email send failed kind=... error=<type>`) and counted once in `shrt_email_send_failures_total`.
- Links in mails are built from `BASE_URL`, never from the request's `Host` header (that header
  is attacker-controlled). Every dynamic value is HTML-escaped; each mail has a plain-text
  part as well.
- Message kinds (`email.KINDS`, also a bounded metric label): `verify`, `reset`,
  `password_changed`, `2fa_enabled`, `2fa_disabled` (account security) and `link_disabled`
  (moderation). The wording lives in `backend/app/account_emails.py`.

### Verification, passwords and 2FA (A)

All under `/api/v1/auth`. "cookie + CSRF" means a session cookie and the
`X-Requested-With: XMLHttpRequest` header. Request and response models are in `schemas.py`
(banner `M8 A`).

| Method | Path | Auth | Request, response |
|---|---|---|---|
| `POST` | `/register` | none | `{email, password}` → `201` `{id, email, created_at}` + session cookie; also emails a verification link |
| `POST` | `/login` | none | `{email, password}` → `200` identity + `shrt_session`, **or** `200 {"mfa_required": true}` + `shrt_mfa` cookie (no session yet) when 2FA is on · `401` (same message for a wrong password and an unknown email) · `429`. Unverified users can log in |
| `POST` | `/login/mfa` | `shrt_mfa` cookie | `{code}` (6-digit TOTP or a recovery code) → `200` identity + `shrt_session` · `401 invalid code` · `401 login expired, start again` (no, expired or superseded pending cookie) · `429` |
| `POST` | `/verify-email` | none | `{token}` → `200 {"verified": true}` · `400 invalid or expired link` (identical for unknown, used and expired). **POST only**: a `GET` is `405` and does not consume the token |
| `POST` | `/resend-verification` | cookie + CSRF | `202 {}` always (also when already verified) · `429` (per user and per IP) |
| `POST` | `/forgot-password` | none | `{email}` → `202 {}` always · `422` only for a malformed address · `429` (per IP and per email) |
| `POST` | `/reset-password` | none | `{token, password}` → `204` · `400 invalid or expired link` · logs out every session, does not log in |
| `POST` | `/change-password` | cookie + CSRF | `{current_password, new_password}` → `200` identity + a fresh session cookie · `403 current password is incorrect` (403, not 401: the SPA signs out on any 401) · `429` |
| `POST` | `/2fa/setup` | cookie + CSRF | → `200 {secret, otpauth_uri, qr_data_uri}` (SVG data URI) · `409` if 2FA is already on. 2FA stays **off** until `/2fa/enable`; calling it again replaces the pending secret |
| `POST` | `/2fa/enable` | cookie + CSRF | `{code}` → `200 {recovery_codes: [10 strings]}` (shown once) · `400 invalid code` · `409` · `429` |
| `POST` | `/2fa/disable` | cookie + CSRF | `{password, code}` (TOTP or recovery code) → `204` · `403 password or code is incorrect` · `409` if off · `429` |

`GET /api/v1/auth/me` returns `email_verified`, `totp_enabled`, `is_admin` and
`verification_required`; register and login keep returning only `{id, email, created_at}`, and
the SPA reads the flags from `/me` after every sign-in.

**Verification.** A verification link is emailed on register (and by "resend"). It opens the
SPA page `/app/verify-email?token=...`, which `POST`s the token. The link must not be a `GET` on
the API: mail scanners and link previews prefetch links and would use the token up before the
user clicks. Unverified users can log in, read, edit and delete, but get `403 verify your email
address to create links, domains or API keys` when creating links (single or bulk), domains or
API keys. `NULL` `email_verified_at` means unverified, with no special case for old accounts
(the migration backfilled everyone who existed). Enforcement is on only when a real sender is
configured (or `REQUIRE_VERIFIED_EMAIL=true`), so a deployment that cannot send mail never
locks anyone out; the app logs a startup warning in that case.

**Tokens (`tokens.py`).** 32 random bytes (`secrets.token_urlsafe(32)`), only the **SHA-256**
is stored, single use via one atomic `UPDATE ... WHERE used_at IS NULL AND expires_at > now`
(two simultaneous clicks cannot both win), a newer token retires the older ones, and a reset also
retires the user's other outstanding reset links. So does **changing your password**: a reset link
requested before the change cannot be used after it. Verify links live 24 hours, reset links 30 minutes. The
SPA reads `?token=` once and then removes it from the address bar (`useUrlToken`, a history `replace`), so
the token does not stay in browser history or leak through a `Referer` header. **SHA-256 here, Argon2 for passwords:** Argon2 is slow on
purpose to make guessing a *low-entropy* secret expensive. A 256-bit random token cannot be
guessed at any speed, so a slow hash would only add latency to every click. The same reasoning
covers recovery codes (64 random bits each, single use, attempt-limited) and API keys.

**Sessions and password changes.** The session cookie is a JWT with an `iat`. Reset and change
set `users.password_changed_at`; `access.session_principal` rejects any cookie issued before it,
which logs out every other device. `iat` has one-second resolution, so that comparison uses the
floor of the change time and on its own would let a cookie issued in the same second survive. So
the same UPDATE that stamps `password_changed_at` also does `session_gen = session_gen + 1` (see
below), and change-password re-issues this device's cookie with the new `gen`; a cookie issued in
the same second as a change or reset is rejected. Reset does not log the user in and does not skip 2FA. A
"password changed" notice is emailed in both cases. A half-finished 2FA login is cancelled if the
password changes between its two steps, and a password login that is still *in flight* when a reset
lands is refused too: Argon2 is slow, so `login` re-reads the stored hash after verifying and
answers `401` (same as a wrong password) if it moved, otherwise the cookie it issued would carry an
`iat` at or after `password_changed_at` and survive the reset. Reset issues no cookie, so nothing is re-issued there.

**Log out everywhere (`sessions_valid_after`).** `POST /api/v1/auth/sessions/revoke-all` (cookie-only, CSRF header required, `204`) sets `users.sessions_valid_after = now` and re-issues the caller's own cookie. This device stays signed in, and every other session stops working. Enabling 2FA (`/2fa/enable`) sets the same column in the same guarded update and re-issues the cookie, so the device that turned 2FA on stays in and earlier sessions (an attacker's, say) are out. `access.session_principal` and the second login step reject a cookie whose `iat` is below the floor of `max(password_changed_at, sessions_valid_after)`. Both floors compare at second resolution, like the password rule, so on their own a cookie issued in the same second as the revoke would survive. To close that gap every session cookie and pending 2FA cookie also carries a `gen` claim, which must equal `users.session_gen`. Every revocation path (log out everywhere, enabling 2FA, password change and password reset) increments `session_gen` in the same SQL statement that sets its floor. Log out everywhere, enabling 2FA and password change then re-issue the caller's cookie with the new value (password reset issues no cookie), so a cookie issued in the same second is rejected (the `iat` floors stay as a second layer). A missing `gen` claim counts as 0, so cookies from before migration `0009` keep working until the next revocation; a `gen` that is not an integer is rejected. A pending 2FA login from before any of these cannot finish. API keys are not affected; they have their own revoke. Settings > Security has the **Log out everywhere** button. Migration `0008` adds the nullable `sessions_valid_after` column and migration `0009` adds `users.session_gen` (`INTEGER NOT NULL`, server default 0); both are additive, see [Database migrations](#database-migrations).

**Enumeration policy.** Nothing reveals whether an address has an account. `forgot-password`
always answers `202` with an identical body; the lookup, token insert and mail all happen in a
background task, so even the response *time* is independent of the answer, and the rate-limit
buckets (per IP and per email) are charged for every call. Verify and reset use one message for
unknown, used and expired tokens. Login hides an unknown email behind a dummy Argon2 verify
(M7), and a wrong password never reveals whether 2FA is on. **Accepted exception:** `register` answers `409` for a taken email, so it does reveal that an address is registered. It is rate limited per IP and per email, and login and forgot-password do not leak. An email-gated signup (no account until the address is verified, no auto-login) was considered and not taken. It was considered and not taken; accepting the `409` is decided (see CURRENT_PLAN).

**2FA (`totp.py`).** Standard TOTP (RFC 6238, `pyotp`): 30-second steps, 6 digits, the previous
and next step accepted for clock drift. A code must be ASCII digits (a non-ASCII digit such as `٣` used to crash the
comparison with a `500`; it is now just an invalid code). Enrolment is *confirm-before-enable*: `setup` stores the
secret but 2FA turns on only after a valid code, so a lost or mis-scanned QR cannot lock the
user out. Login is two steps: the password step returns `{mfa_required: true}` and a signed
`shrt_mfa` cookie (HS256 JWT, 5 minutes, `HttpOnly`, `SameSite=Lax`, scoped to
`/api/v1/auth/login`, signed with a key derived for that purpose, so a session cookie can never
stand in for it or vice versa). The second step takes a TOTP or a recovery code; both steps are
rate limited per IP and per user. Turning 2FA off needs the password **and** a code, so a stolen
session cookie alone cannot remove it. Notice emails go out when it is turned on and off.

- *Replay guard.* An accepted code stays valid for about 90 seconds, so one that was
  shoulder-surfed or logged could be reused. The last accepted time step is stored per user
  (`totp_last_step`) and only a **larger** step is accepted, through one atomic
  `UPDATE ... WHERE totp_last_step IS NULL OR totp_last_step < :step`, so even two simultaneous
  submissions of the same code succeed at most once. The code that confirms enrolment is
  recorded the same way.
- *Recovery codes.* 10 codes (`xxxx-xxxx-xxxx-xxxx`, 64 random bits each), shown once, stored as
  SHA-256 of the normalised code, each spent by an atomic `UPDATE ... WHERE used_at IS NULL`.
- *Secret at rest and `SECRET_KEY` rotation.* The seed is Fernet-encrypted with a key derived
  from `SECRET_KEY` by HKDF (`crypto.py`). If `SECRET_KEY` changes, every session and `shrt_mfa`
  cookie stops verifying (everyone logs in again), and stored seeds can no longer be
  decrypted: TOTP codes are then **rejected** (fail closed, with a log line), never treated as
  "no 2FA". Recovery codes are hashed without `SECRET_KEY` and keep working, so a user can log
  in with one, turn 2FA off and set it up again. Plan a rotation as "everyone re-enrols 2FA".

### API keys (B)

Scripts and the CLI authenticate with an API key instead of the browser session cookie.

**Format:** `shrt_<prefix>_<secret>`, e.g. `shrt_9f3a1c2e_Zk3b...` (43 URL-safe chars). `prefix` is 8
random hex characters (not secret; the Settings page shows it so you can tell keys apart), `secret` is
32 random bytes (256 bits). The server stores only the prefix and `SHA-256(full key)`; the full key is
returned **once**, by `POST /api/v1/keys`, and cannot be recovered. SHA-256 is enough here because a
256-bit random key cannot be guessed at any hash speed, so a leaked table is useless; passwords have
low entropy and need a slow salted hash (Argon2). A fast hash also keeps the per-request lookup cheap
(`WHERE key_hash = ?` on a unique index).

**Scopes** (a key has one or more; keys never get account, domain, key or admin access):

| Scope | Endpoints |
|---|---|
| `links:read` | `GET /api/v1/links`, `GET /api/v1/links/{code}`, `GET /api/v1/links/export.csv`, `GET /api/v1/links/{code}/qr` |
| `links:write` | `POST /api/v1/links`, `POST /api/v1/links/bulk`, `PATCH /api/v1/links/{code}`, `DELETE /api/v1/links/{code}` |
| `stats:read` | `GET /api/v1/links/{code}/stats` |

**Using a key:** send `Authorization: Bearer shrt_...`. No CSRF header is needed (nothing attaches an
API key to a request on its own). Rules:

| Situation | Answer |
|---|---|
| Unknown, malformed, revoked or expired key | `401` + `WWW-Authenticate: Bearer` (one message for all, so a guesser learns nothing) |
| Key lacks the endpoint's scope | `403 {"detail": "API key lacks the links:write scope"}` |
| Session cookie **and** Bearer header together | `400 send either a session cookie or an API key, not both` |
| Another scheme (`Basic ...`) | ignored; the cookie decides |
| Any non-link route (`/api/v1/keys`, `/domains`, `/auth/*`, admin) with a key | `401` (those routes never read `Authorization`) |
| Owner not email-verified, creating links | `403` as for a cookie session |

A key call is charged to **two** buckets: the key's own (`key:<id>`) **and** its owner's user bucket
(`user:<id>`), each with the `RATE_LIMIT_PER_MINUTE` limit. The key bucket throttles a runaway key by
itself; the user bucket means several keys, or keys plus the browser, never add up to more than one
user's budget (nor to more Safe Browsing quota spend). `last_used_at` is written
at most once per minute per key (a conditional `UPDATE`), so busy keys do not turn reads into writes.
Revocation applies on the next request (keys are never cached).

**Managing keys (cookie session + CSRF header only; `/docs` shows the lock on link routes only):**

| Method, path | Body | Response |
|---|---|---|
| `POST /api/v1/keys` | `{name: 1-100 chars, scopes: [..non-empty..], expires_in_days: 1-365 or null}` | `201 {id, name, prefix, scopes, created_at, last_used_at, expires_at, revoked_at, key}`; `403` unverified, `409` at 25 active keys, `422` bad scope or name, `429` rate limit |
| `GET /api/v1/keys` | none | `200 [{id, name, prefix, scopes, created_at, last_used_at, expires_at, revoked_at}]`, newest first, revoked keys included, never the key or hash |
| `DELETE /api/v1/keys/{id}` | none | `204` (idempotent revoke); `404` if it is not yours |

```bash
curl -s https://sho.rt/api/v1/links \
  -H "Authorization: Bearer shrt_9f3a1c2e_YOUR_SECRET" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/some/long/path"}'
# -> 201 {"code": "aB3xYz9", "short_url": "https://sho.rt/aB3xYz9", ...}
```

**CORS note:** `Authorization` is deliberately **not** in the CORS `allow_headers`. A browser on
another origin therefore cannot send a key (the preflight fails), which is by design: keys are for
servers, scripts and the CLI, not for web pages, where a key in JavaScript would be readable by any
XSS. The first-party UI uses the cookie.

## Abuse reports and moderation (D)

Anyone can report a short link; only an admin can act on a report.

| Method | Path | Auth | Result |
|---|---|---|---|
| `POST` | `/api/v1/reports` | public (no cookie, no CSRF header) | `{short_url, category: phishing\|malware\|spam\|illegal\|other, details?: ≤1000, reporter_email?, website?}` → `202 {}` for every well-formed request · `422` schema errors only · `429` rate limited |
| `GET` | `/api/v1/admin/reports?status=open\|dismissed\|actioned&limit&cursor` (`limit` 1–100, default 50; `cursor` = the previous page's `next_cursor`) | admin + 2FA | `200 {groups: [{host, code, link_id, short_url, url_host, owner_email, count, categories, first_at, last_at, disabled, sample_details}], next_cursor}`, grouped by link, newest activity first |
| `GET` | `/api/v1/admin/reports/{host}/{code}` | admin + 2FA | `200 {reports: [...], link: {...} \| null}` |
| `POST` | `/api/v1/admin/reports/dismiss` | admin + 2FA | `{host, code}` → `200 {updated}` |
| `POST` | `/api/v1/admin/links/{id}/disable` | admin + 2FA | `{reason: 1..255}` → `200 {link_id, disabled_at}` · `404` · idempotent (keeps the first timestamp and reason, no second email) |
| `POST` | `/api/v1/admin/links/{id}/enable` | admin + 2FA | `200 {link_id}` · `404` |

Admin endpoints are cookie-only (an API key gets `401`), need the CSRF header on `POST`, and answer
`403 "admin only"` or `403 "admin access requires two-factor authentication"`.

- **Always 202.** The endpoint never says whether the code exists, was already reported, or was dropped, so
  it cannot be used to probe for links. Dropped silently: a filled honeypot, a URL that is not `http(s)`
  with a single path segment, and any host that is not ours (the primary host, its aliases or a verified
  custom domain). Reports about unknown codes are kept with `link_id` NULL so moderators still see abuse
  aimed at typos and deleted links. Only a malformed body (bad category, details over 1000) gets `422`.
- **Honeypot.** The form has a hidden `website` input (`aria-hidden`, off-screen, `tabIndex -1`). People
  never fill it; form-filling bots do, and their report is discarded with the usual 202.
- **Privacy: no raw IPs.** The limiter and the dedupe use `protect.ip_bucket` (IPv4 address, IPv6 `/64`).
  Only `HMAC-SHA256(key derived from SECRET_KEY for "report-ip-v1", bucket)` is stored in `reports.ip_hash`:
  enough to say "this network already reported this link today", useless for identifying anyone without the
  server secret. The optional reporter email is stored as given and shown only to admins.
- **Dedupe.** `UNIQUE (host, code, ip_hash, report_day)` decides, not a check-then-insert, so concurrent
  duplicates are safe: the loser's `IntegrityError` is caught and it still gets 202. Different links, or the
  same link on another day, are separate reports.
- **Rate limit.** `REPORT_RATE_LIMIT_PER_HOUR` (default 10) per network bucket, charged on every call
  including dropped ones.
- **Admins and the 2FA gate.** Admin rights are decided live from the current `ADMIN_EMAILS` (listed, and
  verified where verification is required), never from the stored `users.is_admin`: removing an address
  revokes access on the next request. Admin endpoints also require `totp_enabled_at`, because an admin
  session can take down anyone's links and a stolen password alone must not be enough. A first admin
  enables 2FA in Settings (no email needed), then uses the queue; the page links to Settings when it gets
  the 2FA `403`. Set `ADMIN_EMAILS` identically in Preview and Production (they share one database).
- **Disabling.** Sets `links.disabled_at` / `disabled_reason`, not `flagged_at`: the daily threat rescan
  mirrors the feeds and would clear a flag it did not set (a test pins that it neither sets nor clears
  `disabled_at`). Open reports of the link become `actioned`. Visitors get the 403 "disabled by a moderator"
  page (no reason shown); the owner gets an email with the reason and "contact the operator to appeal"
  (HTML-escaped, sent in the background, a failed send never changes the response). Editing the URL never
  clears a disable and owners have no endpoint to re-enable. Owners see a "Disabled by moderator" badge.
- **Cache.** The disabled state is folded into the cache entry's existing flagged bit (`f`), so the Go
  redirector needs no change. Disable and enable rewrite the entry immediately with `set`
  (`resolve.cache_link`), so a live redirect flips to the 403 page at once with both the Redis and the
  in-process cache. See the [M8 rollout notes](#m8-rollout-notes) for the caveat that applied while production still ran
  M7 code, and `reserve_use` / unlock, which re-check `disabled_at` in SQL instead of trusting the cache.
- **Report links.** The 403 page and the password page link to `{BASE_URL}/app/report?url=<short url>`,
  built from `BASE_URL` and not the request host, because the SPA is not served on custom domains.

## Logs and metrics (E)

Code: `backend/app/logs.py` (formatter, redaction), `observability.py` (middleware, hooks),
`metrics.py` (Prometheus). Tests: `test_logging.py`, `test_request_id.py`, `test_metrics.py`,
and the Go side in `redirector/handler_test.go`.

### Logs

Logs are JSON, one object per line, on stdout (Docker's log driver and Vercel's log drain both
read that; `LOG_LEVEL` sets the level of our own loggers, third-party libraries stay at
WARNING). Every request writes exactly one access line, from a pure-ASGI middleware (not
`BaseHTTPMiddleware`, which runs the app in a second task and breaks `BackgroundTasks`, which
the click write and the emails use).

```json
{"ts":"2026-12-08T10:15:02.113Z","level":"INFO","logger":"shrt.access","msg":"request","request_id":"3f2a9c...","method":"GET","route":"/{code}","code":"promo","status":302,"duration_ms":1.84,"outcome":"hit"}
```

| Field | Meaning |
|---|---|
| `ts`, `level`, `logger`, `msg` | UTC timestamp (ms), level, logger name, message |
| `request_id` | see below; also on every other log line written during the request |
| `method`, `route` | HTTP method and the route **template** (`/api/v1/links/{code}`, `unmatched` for no route), never the raw path |
| `code` | the short code, on redirect requests only (it is in every short URL, so not a secret) |
| `status`, `duration_ms` | response status and wall time (a status of 500 if the app raised) |
| `user_id`, `api_key_id` | who made the request, when authenticated (omitted otherwise) |
| `outcome` | redirect requests only: `hit` (served from the cache), `miss` (DB fallback), `404`, `410`, `403` (flagged or disabled), `unlock` (password accepted) |

`/healthz` and `/metrics` lines are DEBUG so probes do not drown the log; 5xx lines are ERROR.
Exceptions add `exc_type` and `exc` (the traceback text: no local variables).

### Request IDs

Order: `x-vercel-id` (only when running on Vercel, where the edge sets it; it has its own,
looser rule, `^[A-Za-z0-9._:-]{1,128}$`), else a valid incoming `X-Request-ID`, else a generated
one (`uuid4().hex` in Python; the Go redirector uses 16 random bytes as hex, the same 32-hex
shape). Valid means `^[A-Za-z0-9._-]{8,64}$`: the ID goes into a response header and every log
line, so anything else (spaces, quotes, newlines, long values) is replaced, which stops log
injection. The same
pattern is used by nginx (`frontend/nginx.conf` replaces a bad client value with its own
`$request_id`), by Python and by Go, and `testdata/request_id_vectors.json` pins the three
together (the same trick as the other shared vectors). The ID is echoed in the `X-Request-ID`
response header, and a 5xx body is `{"detail": "internal server error", "request_id": "..."}`
(also for an `HTTPException` with a 5xx status): a user can quote the ID and you can grep the
log for it. The exception text goes to the log, never to the client.

The Go redirector uses the same rules, forwards the ID to the API and puts it on the 302s it
serves itself, and adds `request_id` to its existing warn / error lines ("click write failed",
"redis read failed", "proxy to API failed"). It deliberately has no per-request log line (that
would add cost to the hot path), so one ID finds a request in nginx, the redirector's problem
lines and Python's access line.

### What is never logged

Passwords, tokens (email verification / reset, API keys), cookies, `Authorization` headers,
query strings and full destination URLs (a URL is logged as its host, `logs.log_host`). Two
lines of defence:

1. **By construction.** The access line has a fixed list of fields and never sees headers,
   bodies or query strings; the app logs ids, hosts and error *types*.
2. **A filter on the output handler** (`RedactingFilter`) masks the *values* of keys named like
   `password` (also `passwd`), `token`, `secret`, `authorization`, `cookie`, `api_key` (also
   `api-key` and `apikey`), `key_hash`, `code_hash`, `csrf`, `credential`, `otp` and `totp`, matched
   case-insensitively as a substring of the key name (`api_key_id` is an integer id and stays), and scrubs secret-shaped text in messages and
   tracebacks: API keys (`shrt_<8 hex>_<secret>`), `Bearer ...`, JWTs, `token=...` /
   `password=...` pairs, and any `http(s)://` URL down to its host.

`tests/test_logging.py::test_no_secret_reaches_the_logs` drives real flows (register, login,
creating a link with a password, unlock, redirect, an `Authorization` header on a rejected
request, emails through the console and a recording sender) with every `shrt` / `app` log
level at DEBUG, and fails if any password, token, cookie, header value, API key or destination
path / query appears in a captured record or in the JSON output. It looks at the *original*
records, so it catches the app logging a secret even though the handler would mask it. A
negative control logs a key on purpose and checks that the same assertion fails. Adding a flow
is one entry in its `FLOWS` list.

Do not raise the **root** logger (or `sqlalchemy.engine`) to DEBUG on production data: SQLAlchemy /
aiosqlite then log every statement with its bound parameters, which are not redacted by
construction. The default leaves them at WARNING.

### Metrics (`/metrics`, Docker only)

Enabled only when `METRICS_TOKEN` is set. Requests need `Authorization: Bearer <token>`
(compared with `hmac.compare_digest`; 401 otherwise). Without the token the route does not
exist, and it never appears in the OpenAPI schema. nginx forwards `/metrics` to the API, so
scrape the `api` service directly on the compose network and do not rely on the public path.

| Metric | Type | Labels |
|---|---|---|
| `shrt_http_request_duration_seconds` | histogram | `method`, `route` (template), `status_class` |
| `shrt_redirects_total` | counter | `outcome`: hit, miss, 404, 410, 403, unlock |
| `shrt_cache_lookups_total` | counter | `result`: hit, miss |
| `shrt_click_flush_batch_size`, `shrt_click_flush_lag_seconds` | histograms | none |
| `shrt_threat_scan_total` | counter | `result`: runs, partial, scanned, flagged, unflagged, errors |
| `shrt_email_send_failures_total` | counter | `kind` (the fixed email kinds) |
| `shrt_rate_limit_rejections_total` | counter | `limiter`: links, auth, email, report |

Only counters and histograms: a gauge does not add up across workers without extra
configuration, a sum of per-worker counters does. Ratios and quantiles are PromQL, for example
the cache hit ratio
`rate(shrt_cache_lookups_total{result="hit"}[5m]) / rate(shrt_cache_lookups_total[5m])` and
`histogram_quantile(0.95, sum by (le, route) (rate(shrt_http_request_duration_seconds_bucket[5m])))`.
Label values are bounded (route templates, a method clamped to the known set, fixed enums),
never a raw path or user input.

**Why Vercel relies on logs.** Vercel runs many short-lived instances: a counter lives in one
of them, is reset whenever it is discarded, and a scrape would hit a random one. Per-instance
counters are meaningless there, so `/metrics` is never registered on Vercel (the app logs one
INFO line saying so). The access lines carry the same information (route, status, duration,
outcome) and are collected by Vercel's log drain: count and aggregate those instead.

**Multiprocess mode (Docker).** The 4 uvicorn workers are separate processes, so each would
have its own counters. `prometheus_client` multiprocess mode makes each worker write its own
files into `PROMETHEUS_MULTIPROC_DIR` (`/tmp/prometheus`, set in `backend/Dockerfile`), and
`/metrics` merges them. Three caveats:

- The variable must be set **before** `prometheus_client` is first imported (it picks the
  storage then), which is why the Dockerfile sets it as `ENV`. The metric objects are only
  created when `METRICS_TOKEN` is set, so a deployment without it creates no files.
- The container start command first deletes and recreates the directory: files from the
  previous run (a `docker restart` keeps `/tmp`) would otherwise be added to the new counters.
- uvicorn has no hook for a dead worker (gunicorn has `child_exit`), so the files of a
  restarted worker are not marked dead. That is safe because only counters and histograms are
  used: their totals must keep including the dead worker's counts.

Compose scrape example (Prometheus in the same compose project; put the token in a file):

```yaml
# prometheus.yml
scrape_configs:
  - job_name: shrt-api
    metrics_path: /metrics
    authorization: { type: Bearer, credentials_file: /etc/prometheus/metrics_token }
    static_configs:
      - targets: ["api:8000"]
```

Checked with a real `uvicorn --workers 4` and `PROMETHEUS_MULTIPROC_DIR` set: 50 requests
spread over the 4 workers came back as one set of totals in a single `/metrics` response (4
counter and 4 histogram files). In the automated tests two real OS processes write into a
temporary directory and the merged totals are checked.

## Rate limiting (BF23)

- **Per key and per user:** a call made with an API key must pass both the key's own bucket and its owner's user bucket, so several keys never multiply a user's budget (and Safe Browsing quota spend); a runaway key is still throttled on its own.
- **`Retry-After`:** every API `429` carries it, in whole seconds (the limiter's window: 60 for most, 3600 for the email and report limits). The CLI prints it.
- **Which limiter protects what.** All use a sliding window; every limiter is charged before the work is done.

  | Limiter | Setting (default) | Window | Charged by |
  |---|---|---|---|
  | `links` | `RATE_LIMIT_PER_MINUTE` (30), per user | 60 s | `POST /links`; `POST /links/bulk` (one unit per item that passes schema validation); `PATCH /links/{code}` **only when the body includes `url`**, even an unchanged one (it costs a threat lookup); `POST /domains`; `POST /keys` |
  | `auth` | `LOGIN_RATE_LIMIT_PER_MINUTE` (10) | 60 s | register and login (per IP **and** per email, both always charged); `login/mfa` (per IP, then per user); change-password (per user); 2FA enable and disable (per user and per IP); password unlock (per client network and link) |
  | `unlock` | `UNLOCK_LINK_RATE_LIMIT_PER_MINUTE` (30), per link | 60 s | password unlock (`POST /{code}`), charged together with the per-client-network bucket on `auth`; both are always charged |
  | `email` | `EMAIL_RATE_LIMIT_PER_HOUR` (5) | 3600 s | forgot-password (per IP and per email); resend-verification (per user and per IP) |
  | `report` | `REPORT_RATE_LIMIT_PER_HOUR` (10) | 3600 s | `POST /reports`, per client network, charged first (also for reports that are then dropped) |

  - **A refused API-key call can still spend the key bucket.** `allow_all` checks the key's bucket first, so a key throttled by its own bucket never spends the owner's budget. The reverse is accepted: when the owner's bucket is already exhausted, a key call spends its own bucket and is then refused. That costs at most one 60-second window of extra throttling for that key. Refunding it would need a non-atomic check or a new Lua path. Pinned by `tests/test_allow_all.py`.

  Not rate limited: redirects, `DELETE` of a link, the read endpoints (list, info, stats, QR, CSV export), domain verify and delete, key list and revoke, and the admin routes. Edits whose body has no `url` are free too.
- **Client address.** On Vercel it is the `X-Real-IP` header; elsewhere the TCP peer (behind nginx, the `X-Forwarded-For` it sets). Reports and password unlocks bucket IPv6 addresses by `/64`.
- **Redis (production, Vercel):** `RedisRateLimiter` is an exact sliding window: one sorted set per key under `rl2:<key>`, updated by one atomic Lua script that uses Redis' own `TIME`. A client can no longer get about twice the limit by straddling a window boundary. Rejected calls are not recorded.
- **No Redis (dev, single process):** `MemoryRateLimiter` keeps state per process and is bounded: empty keys are deleted, a sweep drops expired keys every 1024 calls, and above `max_keys` (100 000) the least recently used key is evicted. Keys are attacker-chosen (IPs, emails), so unbounded state would be a memory DoS. Trade-off: during a flood of distinct keys a quiet, limited client can be evicted and get a fresh budget.
- **Rollout note (`rl2:` prefix):** M7 code writes `rl:<key>:<n>` counters; M8 writes `rl2:<key>`. During a deploy (or while preview and production share Redis) the two versions count separately, so for one window a client may get both budgets. The old keys expire on their own.
- Tests that run the Redis limiter need `lupa` (dev dependency) so fakeredis can run Lua.

## Command-line tool (C)

`shrt` is a single static binary (Go, module `cli/`) for scripts and terminals. It talks to the
public API with an [API key](#api-keys-b) (`Authorization: Bearer`), never with the browser cookie,
so it sends no CSRF header and keeps no session.

**Install.** Download the archive for your platform from the GitHub release tagged `cli/vX.Y.Z` (the first one appears once a `cli/v*` tag is pushed; until then build from source)
(linux, darwin, windows; amd64, arm64), check it against `SHA256SUMS`, and put `shrt` on your PATH.
Or build from source: `cd cli && go build -o shrt .` (Go 1.24+); a source build reports its version
as `shrt dev`. `go install github.com/BibekTripathy/urlShortener/cli@vX.Y.Z` should work too (the
module lives in `cli/` and its tags are `cli/vX.Y.Z`, the Go convention for that layout), but it
names the binary `cli`, so rename it to `shrt`; this route has not been tested.

The release workflow (`.github/workflows/cli-release.yml`) runs when a tag matching `cli/v*` is
pushed. It builds six binaries (linux, darwin and windows, each for amd64 and arm64); every one of
the six jobs first runs `go test -count=1 ./...`. It cross-compiles with
`CGO_ENABLED=0 go build -trimpath -ldflags "-s -w -X main.version=X.Y.Z"`, packs each binary as
`shrt_<version>_<os>_<arch>.tar.gz` (a `.zip` with `shrt.exe` for Windows), writes `SHA256SUMS` and
publishes a GitHub release with a fixed plain note (it needs only `contents: write`).

**Log in.** Create a key in Settings -> API keys (it needs `links:read` at least: `auth login`
verifies the key with `GET /api/v1/links?limit=1`; `links:write` for create/edit/delete/bulk,
`stats:read` for stats). Then:

```bash
shrt auth login --base-url https://sho.rt     # hidden prompt, nothing is echoed
pass show shrt | shrt auth login               # or pipe the key on stdin (CI, password managers)
```

The key is **never** accepted as an argument or flag: argv ends up in shell history and in `ps`
output. If the base URL is plain `http://` to a host that is not loopback (`localhost`, `127.0.0.1`,
`::1`), every command prints `warning: sending the API key to <host> over plain HTTP; use an https://
base URL` to stderr first, because the key would cross the network readable. It only warns (a local
setup behind a trusted network is legitimate) and never prints the key. An invalid key is not
saved. `shrt auth logout` removes the key from the config file and keeps the base URL (the key
stays valid on the server until you revoke it in Settings). With `--json`, `auth login`
prints `{"logged_in": true, "base_url": ...}`.

**Commands.**

| Command | What it does | API call |
|---|---|---|
| `auth login` / `auth logout` | save / forget the key | `GET /links?limit=1` (verify) |
| `create URL [--alias A] [--expires-in DAYS] [--max-clicks N] [--domain ID] [--password-stdin]` | shorten a URL | `POST /links` |
| `list [--limit N] [--offset N]` | your links, newest first (`--limit` 1–100, default 20; ends with `N of M links`) | `GET /links` |
| `info CODE [--domain ID]` | one link | `GET /links/{code}` |
| `edit CODE [--url U] [--expires-at RFC3339 \| --no-expiry] [--max-clicks N \| --no-max-clicks] [--password-stdin \| --remove-password] [--domain ID]` | change a link (only the named fields are sent; `--no-*` send an explicit `null`). `--expires-at` is converted to UTC, `--max-clicks` must be at least 1, a flag and its `--no-*` opposite together are a usage error, and at least one change is required | `PATCH /links/{code}` |
| `delete CODE [--domain ID]` | delete a link (no prompt: it is a scripting tool) | `DELETE /links/{code}` |
| `stats CODE [--days 7\|30\|90] [--domain ID]` | human clicks (default 7 days), by day, referrers, devices, browsers, OS, sources; bot clicks are reported as excluded | `GET /links/{code}/stats` |
| `qr CODE --out FILE [--size N] [--format svg\|png] [--domain ID]` | write the QR code (`--out` is required; format from the extension by default, `.png` gives png, else svg; `--size` 64–2048, server default 256; `--out -` for stdout) | `GET /links/{code}/qr` |
| `bulk FILE.csv [--domain ID]` | create many links | `POST /links/bulk` (batches of 100) |
| `export [--out FILE]` | all your links as CSV (stdout by default, also with `--json`) | `GET /links/export.csv` |
| `version`, `help` | `version` (also `--version`) prints `shrt <version>`; `help`, `-h` and `--help` print the command list; `shrt CMD -h` prints that command's flags. All exit 0 on stdout | |

`--domain ID` takes the numeric domain id. `info`, `edit`, `delete`, `stats` and `qr` send it as
`?domain_id=`; it is needed only when the same code exists on several of your domains (the API
answers 409 otherwise). `create --domain` sends `domain_id` in the request body to choose the domain
of the new link. `bulk --domain` is the default `domain_id` for CSV rows that have none. `list` and
`export` have no `--domain`. Flags may come before or after the arguments, and `--json` and
`--base-url URL` are accepted before or after the command.

```bash
shrt create https://example.com/some/long/path --alias launch --expires-in 30
# code        launch
# short url   https://sho.rt/launch
# ...
printf '%s\n' "$PASSWORD" | shrt create https://example.com/private --password-stdin --max-clicks 1
shrt list --limit 5
shrt --json info launch | jq .clicks
shrt stats launch --days 30
shrt qr launch --out launch.png --size 512
shrt export --out links.csv
```

**Bulk CSV.** A header row is required; columns (any order): `url` (required), `alias`,
`expires_in_days`, `max_clicks`, `domain_id`, `password`. Empty cells are omitted. A bad row (no URL,
non-numeric or non-positive number, too many fields) is reported with its line number and skipped
locally; the good rows are still sent, and a row the server rejects (taken alias, 422) is reported
the same way. Header names are case-insensitive and may have spaces around them; `expires_in` and
`domain` are accepted as aliases of `expires_in_days` and `domain_id`; a UTF-8 BOM is stripped and
blank lines are skipped. An empty file, an unknown column, a missing `url` column or a header-only
file is a usage error (exit 2) and nothing is sent. A `password` column puts link passwords in a
plain-text file, so delete that file afterwards. `bulk` exits 6 if any row failed, with one caveat:
if a request fails partway (network error, `401`, `429`, `5xx`), `bulk` prints the report so far,
shows the rows it never sent as failed with no detail, and exits with the code of that error (1, 3,
5, …) instead of 6. Example: `url,alias,max_clicks` / `https://a.example,a-one,5`.

**`--domain` takes the numeric domain id.** A key cannot call `/domains` (keys never get domain
access), so the CLI cannot resolve a hostname to an id. Ways to find an id: `shrt list --json` /
`shrt info CODE --json` print `domain_id` and `domain` for every link you already have on that
domain, and the primary domain is the one in your existing links. **Known limitation:** the web UI
does not display domain ids anywhere (its Domains page shows hostnames and DNS records only, and the
Bulk page picks by hostname), so a custom domain with no links yet has no easy way to learn its id
from the UI; call `GET /api/v1/domains` with a browser session (the id is in each item) or create
the first link in the UI.

**Output.** Tables and `key: value` blocks by default. In text mode a command's result and its
confirmation lines (`Logged in to …`, `Logged out …`, `Deleted …`, `Wrote …`, the bulk summary) go
to stdout; errors, the hidden key prompt and the plain-`http` warning go to stderr. With `--json`:

- `create`, `list`, `info`, `edit` and `stats` print the server's own JSON, re-indented (new API
  fields appear without a CLI release);
- `auth login`, `auth logout`, `delete`, `qr --out FILE` and `export --out FILE` and `bulk` print the CLI's own
  small objects, for example `{"logged_in": true, "base_url": "…"}`, `{"deleted": "<code>"}` and
  `{"results": [...], "created": N, "failed": M}` for `bulk` (a per-line report);
- `export` without `--out` writes the raw CSV to stdout even with `--json`, and `qr --out -` streams the raw image the same way;
- errors are a JSON object on stderr: `{"error": {"detail": "...", "status": 404, "exit_code": 4}}`
  (`retry_after` too on a 429).

Use `--json` when a script parses stdout: `shrt --json info launch | jq .clicks` is safe, while text
mode also prints confirmation lines on stdout.

**Exit codes.**

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | generic: network failure, 5xx or any other unmapped HTTP status (405, 413, 415, ...), unexpected response, config or I/O error |
| 2 | usage: bad flag or argument, no base URL, no command or `auth` without a subcommand, an unusable bulk CSV (caught before any request) |
| 3 | auth: 401/403 from the server, or no key configured |
| 4 | not found (404) |
| 5 | rate limited (429); `Retry-After` is printed when the server sends it |
| 6 | validation: 400, 409, 422, or any `bulk` row failed (but see the `bulk` caveat above) |

**Config.** `$XDG_CONFIG_HOME/shrt/config.json` (else the OS default: `~/.config/shrt/` on Linux,
`~/Library/Application Support/shrt/` on macOS, `%AppData%\shrt\` on Windows), file mode `0600` in
a `0700` directory, written atomically (a temp file created `0600`, then renamed). Contents:
`{"api_key": "...", "base_url": "..."}`. A config file that cannot be read or parsed is an error
(exit 1).

| Variable | Use |
|---|---|
| `SHRT_API_KEY` | the key; overrides the file. There is deliberately no key flag |
| `SHRT_BASE_URL` | the base URL (`http` or `https`, with a host); overrides the file |
| `XDG_CONFIG_HOME` | where the config directory lives |

Precedence: `--base-url` > `SHRT_BASE_URL` > file, and `SHRT_API_KEY` > file. The **secret** part of
a key is never printed: `auth login` confirms with the key's non-secret 8-hex prefix
(`shrt_xxxxxxxx***`), and anything key-shaped in an error message is masked to `shrt_<prefix>_***`.
Requests time out after 60 s, and only the first 1 MiB of an error body is read.

**Dependencies, and why not cobra.** The module uses the standard library (`flag` with one
`FlagSet` per subcommand and a small dispatcher) plus **one** extra package,
`golang.org/x/term`, solely to read the key from a terminal without echo. Reading a hidden
password is the one thing the standard library cannot do portably (it needs `termios` on Unix and
console modes on Windows), and `x/term` is the Go team's own, tiny, widely audited package for
exactly that (it pulls in `x/sys`). Cobra would add a framework and a tree of transitive
dependencies to supply what about a dozen commands with a handful of flags need from `flag`:
parsing, per-command help and usage errors. A smaller dependency set also means a smaller
supply-chain surface for a tool that holds a credential. The cost is that we parse flags
interleaved with positionals ourselves (a 20-line helper, `parseArgs`), and there are no shell
completions.

**Tests.** `cd cli && go vet ./... && go test ./...` runs about 50 tests against an `httptest`
server with a private config directory and environment: method, path, `Authorization: Bearer`, the
absence of cookie and CSRF headers, request body shapes, table vs `--json` output, the exit code for
each status, config modes and env overrides, the key being read only from stdin or the prompt,
`--password-stdin`, bulk parsing (BOM, quotes, bad rows, 100-row batches), and `qr`/`export` writing
files. CI runs them in the `cli` job and `scripts/run_tests.sh` writes `results/cli-go-test.json`.

## M8 rollout notes

(Historical: written when previews and production shared one database and Redis. The dev project has since been split off; see [Two projects](#two-projects-production-and-dev).)

Read this before promoting M8 to production, especially when a preview and production share a
database and Redis (the Vercel setup in this repo). The order below is the order to work in.

**1. Merging to `dev` migrates the shared database.** Merging builds a preview, and the Vercel
build step (`python -m app.vercel_build`) runs `alembic upgrade head` (revision `0007`) on the
Neon database. Preview and production **share** that database, so production is running M7 code
against the M8 schema from that moment until M8 is promoted. This is safe because `0007` is
**additive only**: it adds six nullable / defaulted `users` columns, two nullable `links` columns
and four new tables (`api_keys`, `user_tokens`, `recovery_codes`, `reports`). Nothing is dropped
or renamed, and `users.is_admin` has a server default, so the M7 release that is still serving
traffic keeps inserting users and links unchanged. On PostgreSQL the ALTERs run under
`SET LOCAL lock_timeout = '3s'`: if a long transaction holds `users` or `links`, the build fails
fast instead of queueing every request behind the ALTER; just retry the deploy. It backfills
`email_verified_at = created_at` for every existing user (one `UPDATE`; on a very large `users`
table batch it by hand first). Rolling the code back to M7 is safe (it ignores every new column
and table); downgrading the schema is for development only.

**Rolling production back to M7 uses Vercel's Instant Rollback, never a rebuild.** Once the
database is at `0007`, a fresh build of the M7 code cannot succeed: on 2026-12-09 a production
rebuild of M7 (commit `85b70fd`) failed at `python -m app.vercel_build` with
`alembic.util.exc.CommandError: Can't locate revision identified by '0007'` (production has
`MIGRATIONS_REQUIRED=true`, and M7 does not know revision `0007`). The failed build never served
traffic. In Vercel, open Deployments, select the last good production deployment (the M7 one) and
choose **Instant Rollback**. That reuses the existing build and runs no migrations. After an Instant Rollback, Vercel turns off automatic assignment of the production domains, so later production deployments won't go live until one is promoted by hand. Do **not** use
Redeploy on an M7 deployment: it rebuilds and fails. The same applies to any release older than the
database's newest migration.

**2. Set the environment variables before promoting.**
- **Vercel (Project Settings, Environment Variables):** `RESEND_API_KEY` and `EMAIL_FROM`, and
  `ADMIN_EMAILS`, with **the same values in Preview and Production** (admin rights are decided
  live from the current value, and the two share a database). Optionally `REQUIRE_VERIFIED_EMAIL`
  (force the rule on or off) and the limits (`RATE_LIMIT_PER_MINUTE`, `LOGIN_RATE_LIMIT_PER_MINUTE`,
  `EMAIL_RATE_LIMIT_PER_HOUR`, `REPORT_RATE_LIMIT_PER_HOUR`).
- **Docker only:** `METRICS_TOKEN` (and the same variables through `.env`; compose already forwards
  them). Nothing is needed on Vercel: `/metrics` is never registered there (per-instance counters
  are meaningless; use the structured logs), and the path matches the short-code rewrite and
  answers `404`.
- **If they are unset:** without `RESEND_API_KEY` **and** `EMAIL_FROM` the console sender only
  logs one line per message and verification is not enforced, so nobody is locked out (and nobody
  gets a reset email). Without `ADMIN_EMAILS` there is no admin. Admins must enable 2FA in Settings
  before the admin area opens (that needs no email).

**3. Verify the sending domain in Resend** (otherwise Resend refuses `EMAIL_FROM`). In the Resend
dashboard add your domain, then create the DNS records it lists at your DNS provider (Cloudflare
here). Copy each value exactly from the dashboard; they are generated per domain:
- the **SPF** `TXT` record and the **MX** record, both on the sending subdomain Resend shows
  (usually `send`, i.e. `send.<your domain>`);
- the **DKIM** `TXT` record at `resend._domainkey`;
- optionally a **DMARC** `TXT` record at `_dmarc` (your own policy; it is not required to verify).

In Cloudflare set the proxy status of these records to **off (DNS only, grey cloud)**: proxying
would hide the real records from the check (and MX/TXT cannot be proxied anyway). Then press
*Verify* in Resend and wait until the domain shows as verified; use an `EMAIL_FROM` address on that
domain, e.g. `Shrt <no-reply@example.com>`.

**4. Until M8 is promoted, production still runs M7 code** against the migrated database, which
knows nothing about moderation, 2FA or session invalidation:
- M7 never reads `links.disabled_at`. On a cache miss it re-reads the link and fills the
  entry with `f=0`, and its cache refresh after a preview or rescan writes `f` from
  `flagged_at` only. So a link **disabled through a preview is still redirected by production**
  until promotion, and entries M7 refills stay `f=0` until the TTL (`CACHE_TTL_SECONDS`) or the
  next M8 write.
- **The `l2:` cache caveat (owner edits through the OLD code).** An owner edit of a moderated
  link through the old production code rewrites the `l2:` entry with `f=0`, which un-disables it
  in the cache. After promotion, **re-run *Disable*** on such links (idempotent: it rewrites the
  entry with `set`), or delete the `l2:*` keys; a stale entry otherwise lasts up to one TTL.
  M8 never relies on the cache alone for a safety decision: `reserve_use` and the password unlock
  re-read the row and check `disabled_at` in SQL.
- M7 ignores `totp_*` and `password_changed_at`: a 2FA-protected account can be logged into
  with the password alone, and a password change does not log out other sessions there.
- So **do not moderate from a preview, enable 2FA, or rely on "change password logs me out"
  against production data before promoting.**
- **`rl2:` rate-limit keys.** M7 writes `rl:<key>:<n>` counters, M8 writes `rl2:<key>`. While both
  versions run against one Redis (the switch), they count separately, so for **one window**
  (about a minute) a client can have both budgets. The old keys expire on their own.

The cache value keeps its shape `{u,e,id,f,p,m}`: a disabled link sets the same `f` bit as a
threat flag (separate columns, so the rescan cannot undo a moderator), and the Go redirector,
which proxies every `f` entry to Python, is unchanged.

**5. Optional backfill for users created by M7 between the migration and the promotion.** They
have `email_verified_at NULL`, which means unverified, with no special case. It only matters once
verification is required (a real mail sender is configured): they see the banner and can use
"resend". With no sender nothing is required, so nobody is locked out. If you trust them, mark
them verified:
`UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL AND
created_at < '<promotion time>';` (not run automatically: it is a trust decision, and it is
documented here, not executed by any code).

**6. Accepted trade-offs.**
- **Forgot-password budget (F7).** Anyone can use up an address's forgot-password budget (5 per
  hour). That is the deliberate cost of the mail-bomb guard.

**7. The alias `metrics` is now reserved** (nginx routes `/metrics` to the API like `/docs`).
An existing link with that code would be unreachable in the Docker deployment. Check first:
`SELECT 1 FROM links WHERE code = 'metrics';`

**8. `SECRET_KEY` rotation** now has more consequences: all sessions and 2FA-pending cookies
stop verifying, stored TOTP secrets can no longer be decrypted (2FA then fails closed; a user
can sign in with a recovery code, which is hashed independently, and turn 2FA off and on
again) and the per-day report de-duplication restarts.

**9. CORS is unchanged on purpose:** `allow_headers` lists only `Content-Type` and
`X-Requested-With`, so a browser on another origin cannot send `Authorization`. API keys are
for the CLI and servers, not for browser JavaScript.

## Using the app

The SPA is served under `/app` (`/` is a small landing page). Pages marked "logged in" send you to
`/app/login` first and bring you back afterwards.

| Page | Who | What it does |
|---|---|---|
| `/` | everyone | Logged out: a landing page with **Log in** and **Create account** buttons. Logged in: redirects to the dashboard |
| `/app` | everyone | Redirects to `/app/dashboard` |
| `/app/register` | logged out | Email + password (8–128 chars, typed twice). Validated client-side; a taken email shows "An account with this email already exists." On success you are logged in and sent to the dashboard ("Account created. Welcome, …!") |
| `/app/login` | logged out | Email + password. Wrong credentials show "Invalid email or password."; rate limiting shows the API message. For an account with 2FA a second step asks for the authenticator code (or a recovery code, with a toggle) and has **Start over**; the 5-minute window can expire. On success you land on the dashboard (or the page that sent you to login) with a "Logged in as …" notice. Links to **Register** and **Forgot password?** |
| `/app/forgot-password` | everyone | Email form. It always answers "If an account exists for … a reset link is on its way. It works once and expires in 30 minutes." |
| `/app/reset-password` | everyone, with a token | Reads `?token=` from the emailed link (and removes it from the address bar). New password + confirmation (8–128 chars). On success every other session is signed out; 2FA still applies at the next login. Without a token it shows an alert with a link to request a new one |
| `/app/verify-email` | everyone, with a token | Reads `?token=` from the emailed link and `POST`s it once; shows working, done ("Go to your links") or failed (the server's message, a note that links work once and expire after 24 hours). It works without a session |
| `/app/dashboard` | logged in | The home page (**Links** in the sidebar). A create bar at the top (long URL + **Create**; **More options** for alias, expiry in days, password and max clicks; a **Domain** picker appears if you have verified custom domains: default is the primary host, unverified domains are not offered, and the chosen one is sent as `domain_id`), three stat cards (total links, clicks and top link, the last two computed from the loaded page only, no extra API calls), then a table of your links from `GET /api/v1/links`, 20 per page with Previous/Next, plus search (code or URL) and sort (newest, oldest, most or fewest clicks) applied to the loaded page. Each row has a **Copy** button, a **Stats** link and a **⋯** menu with **QR code** (an inline QR preview with **Download SVG** / **Download PNG** buttons), **Edit** (dialog: destination URL, expiry date or "never expires", max clicks, keep / change / remove password; only changed fields are sent; the code cannot change) and **Delete** (confirmation dialog). **Export CSV** downloads all your links from `/api/v1/links/export.csv`. The short URL shows the link's domain; Stats, Edit, Delete and QR pass the link's `domain_id`, so a code you own on several domains always hits the right link. Rows show a lock for password-protected links, a "3/5 uses" badge for max-clicks links (red once used up), a red **Flagged** badge for links flagged by a threat feed and a red **Disabled by moderator** badge for links an admin disabled. Notices confirm "Created …" and "Deleted …" |
| `/app/links/:code` | logged in | Stats for one of your links: all-time clicks, a 7 / 30 / 90 day range toggle (kept in the URL as `?days=`), the period total (with "N bot visits not counted" when there are bots), an inline SVG line chart of clicks per day (no chart library; hover titles on the points, dots hidden beyond 31 days) and breakdowns by referrer, source, device, browser and OS ("No data" when empty), plus a QR preview with SVG / PNG downloads (1024 px), a **Copy** button and the same **Edit** / **Delete** buttons (after a delete you're sent back to the dashboard). Someone else's or a deleted link shows "Link not found." Takes `?domain_id=` (set by the dashboard) and keeps it when the range changes |
| `/app/bulk` | logged in | Bulk create (**Bulk** in the sidebar): paste URLs one per line, or upload a CSV `url[,alias,expires_in_days]` (header row optional, quoted fields and extra columns handled), plus the same **Domain** picker as the shorten form. A preview table flags bad URLs (with the same rules as the server, see [Target URL rules](#target-url-rules)), aliases (3–32 characters, not reserved), days (1–3650), aliases repeated in the batch and rows past 100; only valid rows are sent. After submitting, a per-row results table shows each short URL or the server's error, with **Download results CSV** (generated in the browser, same formula guard) and **Back to preview**. The web flow sends only `url`, `alias` and `expires_in_days`; use the API or the [CLI](#command-line-tool-c) for passwords and click limits in bulk |
| `/app/domains` | logged in | Your custom domains (**Domains** in the sidebar): add a hostname, see each one's status (**Verified** / **Not verified**). Unverified domains show the two DNS records to create, with copy buttons: `TXT _shrt-verify.<host>` = the token and `CNAME <host>` → the service host (apex names that cannot have a CNAME may use A/AAAA records that share an address with it). **Verify** runs the DNS check and shows the server's message (e.g. which record is missing) on failure. **Delete** asks for confirmation; if the domain still has links, a second warning says they will be **permanently** deleted (with their clicks) and only then calls `DELETE …?delete_links=true` |
| `/app/settings` | logged in | **Security:** change password (current + new + confirm; other devices are signed out). **Log out everywhere** signs out every other session, and this one stays signed in. **Two-factor authentication:** *Set up* shows a QR code and the manual key, you confirm with a 6-digit code (*Turn on*), then see ten recovery codes once (**Copy**, **Download** as `recovery-codes.txt`, "I have saved them"); *Turn off* needs your password and a code (TOTP or recovery). **API keys:** a table of your keys (name, `shrt_<prefix>_…`, scopes, last used, expires, status active / revoked / expired) with **Revoke** (confirmation); **Create key** asks for a name (≤ 100 characters), scopes (`links:read` is ticked by default, `links:write`, `stats:read`) and an expiry (30 days, 90 days by default, 1 year or never), then shows the full key **once** with a copy button. That dialog can only be closed with "I have saved it". The button is disabled at 25 active keys |
| `/app/report` | everyone | The public abuse-report form: **Short link** (pre-filled from `?url=`), **What is wrong with it?** (phishing or scam, malware, spam, illegal content, something else), **Details** (optional, 1000 characters with a live counter) and an optional email. A hidden `website` honeypot field catches bots. It confirms with "Thanks, we will review it." and shows a message on `429` |
| `/app/privacy` | everyone | The privacy notice: what click records, IP addresses, accounts, cookies and third parties involve. It is linked from the footer, the sidebar ("Privacy"), the shorten form and the home page. See [Privacy and data collected](#privacy-and-data-collected) |
| `/app/admin/reports` | admins | The moderation queue (**Admin** in the sidebar, shown only to admins): a status filter (Open, Actioned, Dismissed), reports grouped by link with category badges and sample details, **Show reports** (all reports of one link), **Dismiss** (Open tab only), **Disable** (asks for a required reason, up to 255 characters; the owner is emailed) and **Re-enable**, and **Load more**. Non-admins see "You are not an admin."; admins without 2FA see a notice that links to Settings |
| anything else | everyone | A "Page not found" page with a **Back home** link |

- **Shell and session state:** on startup the app calls `GET /api/v1/auth/me`. Logged-out pages show a slim top bar with **Log in / Register**, a theme switch and a footer **API** link (to `/docs`). Logged-in pages use a left sidebar (**Links**, **Bulk**, **Domains**, **Settings**, **Admin** for admins, an **API docs** link, your email, the theme switch and **Log out**) that collapses into a top bar with a **Menu** button below 768px. Logging out returns to `/app/login` with "You have been logged out."
- **Verify banner:** where email verification is required and your address is unverified, every logged-in page shows a banner with a **Resend email** button.
- **Theme:** the palette is the app's own set of colour tokens, not a third-party theme. A three-way **System / Light / Dark** switch (in the top bar or sidebar) picks the theme. The choice is stored in `localStorage` under `shrt-theme` (System removes the key), and a small inline script sets it before React starts so the page does not flash. System follows the operating system's light or dark setting.
- **API client** (`frontend/src/api.ts`): every request uses `credentials: 'include'` so the httpOnly session cookie is sent, and every non-GET request adds `X-Requested-With: XMLHttpRequest` (the backend's CSRF check). A `401` from any authenticated call clears the session and redirects to `/app/login` ("Please log in to continue."); `/auth/me` and `/auth/login` handle their own `401`s. The base URL is empty (same origin) unless `VITE_API_BASE` was set at build time.
- Links are not kept in `localStorage`; the dashboard is the list of your links. The only thing the app stores in the browser is the theme choice.

### Accessibility

- Keyboard: the **⋯** menu supports the arrow keys, Home, End and Escape (focus returns to its button); Escape and a click outside close the edit dialog; destructive confirmations focus **Cancel** first; the one-time API key dialog cannot be dismissed by Escape or a click outside, only by its button. There are no keyboard shortcuts and no skip link.
- Focus and motion: `:focus-visible` outlines everywhere and an accent border on focused inputs; `prefers-reduced-motion` turns transitions off.
- Semantics and labels: `aria-current` on the active nav link; `aria-expanded` and `aria-controls` on the mobile menu, **More options** and the **⋯** menu; `role="menu"` and `menuitem` on that menu; `role="dialog"` with `aria-modal` on dialogs; table headers with `scope="col"` and a screen-reader-only "Actions" header; `<time dateTime>` for dates; `aria-label` on the search box, sort select, pagination and range toggle (`aria-pressed` on its buttons).
- Forms: `aria-invalid` and `aria-describedby` on invalid fields with inline error text, `noValidate` with the app's own messages, correct `autocomplete` values (`email`, `current-password`, `new-password`, `one-time-code`) and `inputMode="numeric"` on number fields. Errors use `role="alert"` and notices `role="status"`; the report counter is `aria-live="polite"`.
- Non-text content: the lock and flag badges carry text alternatives; the line chart has `role="img"` with a summary label and a `<title>` on each point; the theme radios have screen-reader labels.
- Colour: a light and a dark theme, plus a System option that follows the operating system.

## Local development

### Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| Python | 3.13 or newer (`requires-python >=3.13`); the Docker image uses 3.14 | backend |
| [uv](https://docs.astral.sh/uv/) | any recent release (the Docker image pins 0.13) | backend dependencies (`uv sync`, lockfile `backend/uv.lock`) |
| Node.js and npm | 24 (CI and the frontend image use it; `package.json` sets no `engines`) | frontend |
| Go | 1.24 or newer | redirector and CLI. Optional for the rest: `scripts/run_tests.sh` skips the Go suites when `go` is missing |
| Docker with Compose v2 | CI uses `docker compose up --wait` | the Docker deploy and its smoke test |
| PostgreSQL | 17 (`postgres:17-alpine` in compose) | optional locally; the default is SQLite |
| Redis | 8 (`redis:8-alpine` in compose) | optional locally; without it an in-process cache is used |

nginx 1.29 (the frontend image) is only needed inside Docker. No system packages are needed beyond
the tools above.

### Ways to run it

**1. Backend only, SQLite, no other services.** With no `DATABASE_URL` the backend uses
`sqlite+aiosqlite:///./dev.db` and creates its tables itself (`AUTO_CREATE_TABLES` is on outside
Vercel). Settings are read from the environment and from a `.env` file in the directory you start
it from.

```bash
# backend → http://localhost:8000 (also serves redirects, /docs and /redoc)
cd backend && uv sync && .venv/bin/uvicorn app.main:app --reload
```

Without `SECRET_KEY` the backend makes a random one per process and logs a warning, so sessions
do not survive a restart: set one in `backend/.env` if that bothers you.

**2. Backend + frontend dev server.**

```bash
# frontend → http://localhost:5173 (proxies the API to :8000; same origin, so the session cookie just works)
cd frontend && npm install && npm run dev
```

**3. Backend with Postgres and/or Redis.** Run your own Postgres 17 and Redis 8 (the compose file
does not publish their ports) and point the backend at them, for example in `backend/.env`:
`DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/dbname` and
`REDIS_URL=redis://localhost:6379/0`. With `REDIS_URL` the cache, the rate limiters, the click
buffer and the threat-refresh lock live in Redis; without it each process keeps its own (with more than one process the in-process redirect cache uses the short `MEMORY_CACHE_TTL_MULTI_SECONDS` TTL).

**4. The whole stack in Docker:** `docker compose up -d --build`, see [Deploy](#deploy).

**5. The Go redirector next to a local API** (it only helps if the API runs with
`CLICK_MODE=buffered` and shares the same Redis; the redirector answers on `:8080` and needs the
request's `Host` to match the primary host):

```bash
cd redirector && REDIS_URL=redis://localhost:6379/0 API_URL=http://localhost:8000 go run .
```

**6. The CLI:** `cd cli && go build -o shrt .`, see [Command-line tool](#command-line-tool-c).

### Frontend scripts and the Vite dev proxy

| Command (in `frontend/`) | What it does |
|---|---|
| `npm run dev` | Vite dev server on port 5173 |
| `npm run build` | `tsc -b && vite build`: type-check, then bundle into `dist/` |
| `npm test` | `vitest run` (jsdom; also writes `results/frontend-junit.xml`) |
| `npm run lint` | `oxlint` (rules in `.oxlintrc.json`) |
| `npm run preview` | `vite preview`, serves the built `dist/` |

The dev server proxies only `/api`, `/docs` and `/openapi.json` to `http://localhost:8000`.
`/healthz`, `/redoc`, `/metrics` and **short-code paths are not proxied**, so a short link opened on
port 5173 does not redirect. Short links are built from `BASE_URL`, which defaults to
`http://localhost:8000`, so open them there; redirects through nginx work in Docker and on Vercel.
The app has no base path: it is served from `/` with its routes under `/app`. To host the SPA on
another origin, build it with `VITE_API_BASE=https://api.example.com` (see [Other variables](#other-variables)).

### Database migrations

Schema changes are managed with Alembic (`backend/alembic.ini`, `backend/migrations/`). The
revisions form one linear chain:

| Revision | Adds |
|---|---|
| `0001_baseline` | `links` |
| `0002_users` | `users`, `links.owner_id` |
| `0003_clicks` | `clicks` |
| `0004_link_deleted_at` | `links.deleted_at` (soft delete) |
| `0005_domains` | `domains`, the primary-domain row seeded from `BASE_URL` (fallback `localhost`), `links.domain_id`, unique `(domain_id, code)` |
| `0006_access_and_threats` | `threat_urls`, link password hash, `max_clicks`, `uses`, `flagged_at`, `flag_reason` |
| `0007_accounts_api_abuse` | account columns on `users` (email verification, password change time, 2FA), `links.disabled_at` / `disabled_reason`, tables `api_keys`, `user_tokens`, `recovery_codes`, `reports` |
| `0008_sessions_valid_after` | `users.sessions_valid_after` (nullable, additive): set by "log out everywhere" and by enabling 2FA; sessions issued before it are rejected |
| `0009_session_gen` | `users.session_gen` (`INTEGER NOT NULL`, server default 0, additive): the generation a session or pending-2FA cookie must carry; "log out everywhere", enabling 2FA, password change and password reset increment it, so same-second cookies are rejected too |

`app.init_db` handles databases that `create_all` built (dev and tests): one without `users.session_gen` is stamped `0008` (if it has `users.sessions_valid_after`) or `0007` (if not) before upgrading, so the newer migrations add their columns; one that has `users.session_gen` is stamped to head. The migration URL is `DATABASE_URL_UNPOOLED` when it is set (DDL should not go through
PgBouncer), else `DATABASE_URL`. The Vercel build step looks at one more variable, see
[Deploy on Vercel](#deploy-on-vercel).

```bash
cd backend
.venv/bin/python -m app.init_db          # upgrade to head (waits for the DB, stamps old DBs)
.venv/bin/python -m app.init_db --force  # same, even when RUN_MIGRATIONS_ON_STARTUP is off
.venv/bin/alembic upgrade head           # or plain alembic
.venv/bin/alembic revision --autogenerate -m "describe change"   # new migration
```

`app.init_db` stamps databases that have tables but no `alembic_version` table (created before
migrations existed, or by `create_all`) at the revision that matches their tables, then upgrades.
The checks run in this order and the first match wins:

| What the database has | Stamped as |
|---|---|
| `links.uses` and `users.session_gen` (a current `create_all` DB) | `head` |
| `links.uses`, `users.sessions_valid_after`, but no `users.session_gen` | `0008` |
| `links.uses`, `users.email_verified_at`, but no `users.sessions_valid_after` | `0007` |
| `links.uses`, but no `users.email_verified_at` (an M7 DB) | `0006` |
| a `domains` table (but no `links.uses`) | `0005` |
| `links.deleted_at`, no `domains` table (pre-M5) | `0004` |
| a `clicks` table, no `links.deleted_at` (pre-M4) | `0003` |
| a `users` table, no `clicks` (pre-analytics) | `0002` |
| only `links` (a v0.1 DB) | `0001` |

The decision uses columns, not just tables, because `create_all` adds missing tables but never adds
columns to an existing one. Migrations `0006` and `0007` are additive on purpose (production safety:
see [M8 rollout notes](#m8-rollout-notes)); downgrades are for development only, and the `0005`
downgrade is refused while links on custom domains exist. In dev and tests `AUTO_CREATE_TABLES=true`
still creates tables directly with `create_all`.

### Tests

`./scripts/run_tests.sh` runs every suite and records the result:

1. it creates `results/`;
2. **backend:** creates `backend/.venv` if missing, runs `uv sync` (dev group included) and
   `pytest -q -rf --junitxml=results/backend-junit.xml`;
3. **frontend:** runs `npm ci` only if `node_modules` is missing, then `npx vitest run` (the JUnit file
   `results/frontend-junit.xml` comes from `vite.config.ts`);
4. **redirector and CLI:** `go test -count=1 -json ./...` into `results/redirector-go-test.json` and
   `results/cli-go-test.json`; if `go` is not installed it prints a skip line and removes that report;
5. `scripts/summarize.py` writes `results/SUMMARY.md` **and rewrites the block between
   the test table under "Test results" at the top of this README**, i.e. the block between its
   `TESTS:START` and `TESTS:END` HTML comments (a suite with no report shows
   "not run"; a Go package that fails without a failing test counts as one failure);
6. the script exits non-zero if any suite failed.

So running it changes tracked files (`README.md` and `results/*`), even when tests fail, and it
does not run the linters (CI does). Run one suite on its own:

| Suite | Command |
|---|---|
| Backend | `cd backend && .venv/bin/pytest` (config in `pyproject.toml`: `asyncio_mode = "auto"`, tests in `tests/`) |
| Frontend | `cd frontend && npx vitest run` (or `npm test`) |
| Redirector | `cd redirector && go test ./...` |
| CLI | `cd cli && go vet ./... && go test ./...` |

Backend tests use a temporary SQLite database and fakeredis; the Redis rate-limiter tests need
`lupa` (a dev dependency) so fakeredis can run Lua. `testdata/` holds JSON vectors shared between
languages: `redirect_vectors.json`, `request_id_vectors.json` and `useragent_vectors.json` are read
by both the Python tests and the Go redirector tests, so the two implementations cannot drift apart.
`redirect_vectors.json` also holds `short_codes` (the short-code shape, `[A-Za-z0-9_-]{3,32}`, ASCII only)
and `redis_keys` (the link cache key `l2:<host>:<code>` and the click-buffer key names). `reserved_aliases.json` is shared by the Python tests and the frontend (vitest) tests, so the reserved-alias lists in the backend and the Bulk page cannot drift apart either. `target_url_vectors.json` does the same for the target-URL rules: the userinfo, local and private, and malformed-host cases, and every edge of the refused ranges, run against `validate_url` (`backend/tests/test_shared_vectors.py`) and the Bulk preview's `validateUrl` (vitest).

### Lint and format

CI runs these (they are not part of `run_tests.sh`):

| Part | Command |
|---|---|
| Backend | `cd backend && .venv/bin/ruff check app tests` (line length 100) |
| Frontend | `cd frontend && npx oxlint src`, then `npm run build` (the build type-checks) |
| Redirector and CLI | `go vet ./...` and `gofmt -l .` (must print nothing; fix with `gofmt -w .`) |

### Benchmarks

| Script | What it does |
|---|---|
| `scripts/bench.py` | `backend/.venv/bin/python scripts/bench.py [base_url] [seconds] [procs] [conns_per_proc] [--label before\|after\|...]`. Defaults: `http://localhost:8080`, 10 s, half the CPUs (at least 2) processes, 16 connections each. It measures `GET /healthz` (a baseline) and `GET /{code}` (a redirect), reports req/s, p50 / p95 / p99, errors and the share answered by the Go fast path (`X-Served-By: redirector`), and waits 3 s for clicks to flush. With `--label` it rewrites that labelled block in `results/BENCHMARK.md`; without it, it only prints |
| `scripts/bench_cpu.py` | `backend/.venv/bin/python scripts/bench_cpu.py <compose-project> [base_url] [seconds]`. Reads each container's CPU counter from `/sys/fs/cgroup` and divides by the redirects served (4 processes × 16 connections), giving CPU µs per redirect per container. Linux host only |

Both expect a running Docker stack. Results and raw tables are in [results/BENCHMARK.md](results/BENCHMARK.md).

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on pushes to `main` and `dev` and on every
pull request. A push to another branch without a pull request does not run it.

| Job | What it does |
|---|---|
| `test` | Sets up uv, Node 24 and Go (the version in `redirector/go.mod`). Lints the backend (`ruff check app tests`), lints and builds the frontend (`oxlint src`, `npm run build`), vets and format-checks the redirector (`go vet`, `gofmt -l`), then runs `./scripts/run_tests.sh` (which includes the CLI's Go tests) and uploads `results/` as the `test-results` artifact (always, also on failure) |
| `cli` | Runs on its own, without Node or Python, so a CLI failure shows up quickly: `go vet`, `gofmt -l` and `go test -count=1 ./...` in `cli/` |
| `docker` | Runs after `test`. Writes a throwaway `.env`, runs `docker compose up -d --build --wait`, and smoke-tests the stack: register, create a link, a first redirect that is a cache miss (`302`, no `X-Served-By`), a second one answered by the Go fast path (`X-Served-By: redirector`, `no-store`), `POST` unlock on a plain link (`405`), a password link (`200` form, `401`, `303`), a one-time link (a preview bot does not spend the use), `/healthz`, the SPA under `/app/dashboard`, `/apple` answering `404` JSON, and the clicks reaching the database. It prints `docker compose logs` on failure |

[`.github/workflows/cli-release.yml`](.github/workflows/cli-release.yml) builds and publishes CLI
releases; it runs on pushed `cli/v*` tags only, see [Command-line tool](#command-line-tool-c).

## Deploy

```bash
cp .env.example .env     # then change POSTGRES_PASSWORD and SECRET_KEY, and set BASE_URL (your public domain)
docker compose up -d --build
```

> **Change the placeholder secrets.** `.env.example` ships `POSTGRES_PASSWORD=change-me` and
> `SECRET_KEY=change-me-to-a-long-random-string`. They are not empty, so docker compose's "must be
> set" guards accept them and the stack starts. Anyone who knows these values can forge session
> cookies and read the database password. Generate real ones (for example
> `openssl rand -base64 48` for `SECRET_KEY`) before exposing the stack.

The API container runs `python -m app.init_db` (Alembic `upgrade head`) before starting the workers.
The app is served on `PORT` (default 8080). Put it behind a TLS-terminating proxy (Caddy, Traefik, Cloudflare) on any VPS.
Behind such a proxy, nginx's `$remote_addr` is the proxy: enable nginx's `real_ip` module
(`set_real_ip_from <proxy address>; real_ip_header X-Forwarded-For;`) so rate limits see clients.

### Docker Compose details

| Service | Image | Published port | Health check | Notes |
|---|---|---|---|---|
| `web` | built from `frontend/` (node 24 build, `nginx:1.29-alpine`) | `${PORT:-8080}` → 80 (the only published port) | none | Serves the SPA, routes everything else, see [Architecture](#architecture). Starts after `api` and `redirector` |
| `api` | built from `backend/` (`python:3.14-slim`, uv, runs as a non-root user) | none | image check: `GET /healthz` on `127.0.0.1:8000` | Runs migrations, then uvicorn with `WORKERS` workers (default 4). Starts after `db` is healthy and `redis` has started |
| `redirector` | built from `redirector/` (distroless, non-root) | none | image check: `/redirector -healthcheck` every 5 s | See [Go redirector](#go-redirector) |
| `db` | `postgres:17-alpine` | none | `pg_isready -U shrt` every 5 s | Database and user `shrt`; password from `POSTGRES_PASSWORD` (required) |
| `redis` | `redis:8-alpine` | none | none | `--maxmemory 128mb --maxmemory-policy allkeys-lru --save ""` |

- **Volumes:** one named volume, `pgdata`, holds the Postgres data. `docker compose down` keeps it;
  **`docker compose down -v` deletes it, and with it every user, link and click.** Redis has no volume.
- **Redis is a cache and a buffer, not storage.** It has no persistence (`--save ""`) and evicts
  least-recently-used keys at 128 MB. After a Redis restart the link cache refills from the database
  and rate-limit counters start over, and clicks that were buffered but not yet flushed (up to
  `CLICK_FLUSH_SECONDS`, 2 s) are lost. Under memory pressure eviction can drop such keys too.
- **Compose-level variables** (set in `.env`): `POSTGRES_PASSWORD` and `SECRET_KEY` are required;
  `BASE_URL` (default `http://localhost:8080`, and `CORS_ORIGINS` is derived from it), `PORT`
  (8080), `WORKERS` (4), `COOKIE_SECURE` (`true`), `SESSION_DAYS` (7), and the optional keys for
  scanning, email, admins, metrics and logging listed in the [configuration table](#configuration-backend-env-vars).
  `CLICK_EVENTS_MAX` (`100000`) caps the click-event list and is passed to both the API and the redirector. `CLICK_MODE=buffered` is fixed (the redirector needs it). `CRON_SECRET`, the `VERCEL_*` variables and
  `DATABASE_URL_UNPOOLED` are not passed through; Docker uses the in-process threat-refresh loop, not the cron.
- **Only a fixed list reaches the `api` container.** `docker-compose.yml` forwards `DATABASE_URL`,
  `REDIS_URL`, `BASE_URL`, `CORS_ORIGINS`, `WORKERS`, `SECRET_KEY`, `COOKIE_SECURE`, `SESSION_DAYS`,
  `URLHAUS_AUTH_KEY`, `SAFE_BROWSING_API_KEY`, `THREAT_REFRESH_HOURS`, `RESEND_API_KEY`, `EMAIL_FROM`,
  `REQUIRE_VERIFIED_EMAIL`, `LOG_EMAIL_BODIES`, `ADMIN_EMAILS`, `METRICS_TOKEN`, `LOG_LEVEL`,
  `TOTP_ISSUER`, `CLICK_MODE` and `CLICK_EVENTS_MAX`. Every other setting (the rate limits, `CODE_LENGTH`, `MAX_URL_LENGTH`,
  `CACHE_TTL_SECONDS`, `CACHE_MAX_ITEMS`, `MEMORY_CACHE_TTL_MULTI_SECONDS`, `UNLOCK_LINK_RATE_LIMIT_PER_MINUTE`, `CLICK_FLUSH_SECONDS`, `CUSTOM_DOMAIN_TARGET`,
  `DNS_TIMEOUT_SECONDS`, `HTTP_TIMEOUT_SECONDS`, `URLHAUS_FEED_URL`, `DB_*`, ...) does nothing in
  Docker, even if it is in `.env`, until you add it to the `api` service's `environment:` block.
  Custom domains in Docker therefore CNAME to the `BASE_URL` host unless you add `CUSTOM_DOMAIN_TARGET`.
- **Metrics:** set `METRICS_TOKEN` to enable `/metrics`, and scrape the `api` service on the compose network (see [Logs and metrics](#logs-and-metrics-e)).

### Go redirector

`redirector/` is a small Go service (module `shrt/redirector`, one runtime dependency: the Redis client; miniredis is test-only).
In the Docker deploy nginx sends it every path that looks like a short code
(`^/[A-Za-z0-9_-]{3,32}$`). Vercel does not use it: there every request goes to FastAPI.

**What it does for each request.** It keeps or creates an `X-Request-ID` (valid means 8–64 characters
of `[A-Za-z0-9._-]`; otherwise 16 random bytes as hex). `GET`/`HEAD /healthz` answers
`200 {"status":"ok","service":"redirector"}` (only the container health check reaches it; nginx sends
`/healthz` to the API). Anything that is not a `GET`, a path that is not a short code, or an empty
host is proxied. For a code it reads `l2:{host}:{code}` from Redis once, within `REDIS_TIMEOUT`:

- A missing key is a plain miss; another Redis error is a miss too, logged as a throttled warning
  (at most one line per 10 s per message, with a suppressed count). Both are proxied to the API.
- The entry is decoded **fail-closed**: an unknown JSON key means "proxy". It is answered here only if it has a
  non-empty `u`, an `id`, is not expired, and `f`, `p` and `m` are each an explicit `false`.
  A missing or `null` flag counts as "not plain". That also covers a link disabled by a moderator,
  because its state is folded into `f`; tombstones (`u: null`) are proxied and answered `410` by Python.
- On a hit it records the click **before** answering (the write is not tied to the client's connection,
  so a visitor who hangs up still counts). If that write fails, the `302` is **still served** and one click
  is lost, with a throttled warning. The click is appended to the same Redis buffer Python uses
  (`clicks:events:id`, plus `clicks:pending:id` for non-bot clicks), with a device, browser and OS
  derived by a Go port of the Python user-agent rules, the `Referer` host and the `?src=` tag; no IP
  address or raw user agent. This is why the API needs `CLICK_MODE=buffered`.
- The response is `302` with an empty body, `Location` quoted like Starlette does, `Cache-Control: no-store`
  and `X-Served-By: redirector`.
- Proxied requests go to `API_URL` with the original `Host`; `X-Forwarded-For` keeps nginx's value and gets
  the redirector's peer appended, `X-Forwarded-Proto` is kept, and `X-Request-ID` is forwarded (the
  API's copy of it is dropped from the response, so it is not duplicated). If the API is unreachable the
  redirector answers `502`.

It never writes cache entries or sets TTLs: only Python does, with `CACHE_TTL_SECONDS`.

| Variable | Default | Meaning |
|---|---|---|
| `LISTEN_ADDR` | `:8080` | listen address (also used by `-healthcheck`) |
| `API_URL` | `http://localhost:8000` | the backend to proxy to; must be an absolute URL, else it exits with status 2 (compose: `http://api:8000`) |
| `REDIS_URL` | `redis://localhost:6379/0` | the Redis the API uses (compose: `redis://redis:6379/0`) |
| `CLICK_EVENTS_MAX` | `100000` | cap of the Redis click-event list. Each click is `RPUSH`ed and then `LTRIM`med in the same `MULTI`, keeping the newest events. Past the cap, the events are dropped and counted (a throttled warning, `click events dropped: buffer full`). A positive integer; a bad value fails at startup. Must equal the API's `CLICK_EVENTS_MAX` (compose sets both from one value) |
| `REDIS_TIMEOUT` | `100ms` | a Go duration, must be positive (else exit 2). It is the dial, read, write and pool-wait budget for every Redis call. A slow or unreachable Redis on the **lookup** turns into "proxy to the API" within this time; a slow click write delays the redirect by at most this much |

Timeouts: the HTTP server uses 5 s for request headers, 30 s to read a request, 60 s to write a
response (proxied calls included) and 120 s idle (longer than nginx's keepalive, so nginx closes
first); on `SIGTERM` or interrupt it drains in-flight requests for up to 8 s. The upstream transport
dials in 5 s, waits 30 s for response headers, keeps up to 128 idle connections and closes them after
4 s idle (below uvicorn's 5 s keepalive). Redis calls are not retried. The flag `-healthcheck` probes
`LISTEN_ADDR` with a 2 s timeout and exits 0 or 1. Logs are JSON lines on stdout: `redirector listening`,
`shutting down`, and the warn / error lines above (`click write failed; redirect served anyway`,
`redis read failed; proxying to the API`, `proxy to API failed`); there is no per-request line.

The image is a static `CGO_ENABLED=0` build on `golang:1.24-alpine`, run on `distroless/static` as
non-root, port 8080 (not published), with `HEALTHCHECK` every 5 s (3 s timeout, 3 retries).

## Deploy on Vercel

The whole app (React SPA + FastAPI API) deploys as **Vercel projects**, production and dev (see [Two projects](#two-projects-production-and-dev)), using
[Vercel Services](https://vercel.com/docs/services) (beta). The Docker deploy above is unchanged:
every Vercel-specific behaviour is switched on only when `VERCEL` is set (Vercel sets it).

### Two projects: production and dev

The repository is deployed as two Vercel projects. Both are linked to `BibekTripathy/urlShortener` and both use the same `vercel.json`.

| | `urlshortener` (production) | `urlshortener-dev` (dev website) |
|---|---|---|
| Production branch | `main` | `dev` |
| Domain | `s.bibektripathy.com` (primary, `BASE_URL`), plus `shrt.bibektripathy.com` (308 to `s.`) and `urlshortener-azure-sigma.vercel.app` | `shrtdev.bibektripathy.com` |
| Database and Redis | its own Neon Postgres and Upstash Redis | its own, separate Neon database (initially empty); no Redis (in-process cache and rate limits) |
| Ignored Build Step | `[ "$VERCEL_GIT_COMMIT_REF" != "main" ]`: builds only `main`. Previews of other branches are not built, so none runs migrations against the production database | `[ "$VERCEL_GIT_COMMIT_REF" = "main" ]`: skips `main`. `dev` builds as its production; feature branches build as previews against the dev database |

The `urlshortener-dev` project was created on 2026-12-10. Set these variables on it only:

- Required:
  - `BASE_URL=https://shrtdev.bibektripathy.com`;
  - `SECRET_KEY`, a new value, not the production one;
  - `MIGRATIONS_REQUIRED=true`;
  - `CRON_SECRET`, a new value;
  - `ADMIN_EMAILS`;
  - the Neon variables that the Storage connection adds (`DATABASE_URL`, `DATABASE_URL_UNPOOLED`, `POSTGRES_URL_NON_POOLING`, and the rest). There is no `REDIS_URL` on dev, because the project has no Redis.
- Optional:
  - `CACHE_TTL_SECONDS=60`. Without Redis, an edited or deleted link can take up to `CACHE_TTL_SECONDS` (default 1 h) to show on other instances; 60 shortens that.
- Not set on dev yet, so these features are off there: `RESEND_API_KEY` and `EMAIL_FROM` (dev delivers no email: `ConsoleSender` logs a one-line note, not the message, so verify and reset links are unavailable, and email verification is not required), `SAFE_BROWSING_API_KEY` and `URLHAUS_AUTH_KEY`, and `VERCEL_API_TOKEN` (and `VERCEL_TEAM_ID` for a team-owned project), so there is no custom-domain auto-attach on dev.

**DNS for the dev site.** The Cloudflare CNAME `shrtdev` pointing to `e7977035f50d6122.vercel-dns-017.com` is configured, set to **DNS only** (grey cloud), and Vercel reports it as correctly configured.

> **Never point the dev project at the production database.** On startup the backend renames the database's primary-domain row to the `BASE_URL` host (`service.ensure_primary_domain`). A dev deployment with `BASE_URL=https://shrtdev...` on the production database would rename production's `s.bibektripathy.com` row, and every production short link would stop resolving.

> **Dev must not share production's Redis either.** Rate-limit keys (`rl2:user:{id}`, `rl2:key:{id}`, and so on) carry no host or environment, so dev's `user:1` and production's `user:1` would share one bucket. The threat-refresh lock (`threats:refresh:lock`) has no host or environment either. Link-cache keys (`l2:{host}:{code}`) include the host, so they collide only if both projects serve the same hostname. That is why dev has its own database and no Redis.

**Workflow.**

1. Work lands on `dev` and deploys to `shrtdev.bibektripathy.com`.
2. A release bumps the version on `dev`, fast-forwards `main` to `dev`, and tags `vX.Y.Z` on `main`. The production project builds `main` to `s.bibektripathy.com`.

**How it is wired** (`vercel.json`): two services, `frontend` (root `frontend/`, Vite, output
`dist`) and `backend` (root `backend/`, FastAPI, entrypoint `app.main:app`, one Python function on
Fluid compute; dependencies from `pyproject.toml` + `uv.lock`, dev group not installed).
`vercel.json` sets no region, memory or `maxDuration`, so the platform defaults apply. The one
cron job calls `GET /api/v1/internal/threats/refresh` daily at 04:00 UTC.
Top-level rewrites reproduce the nginx routing; the first match wins:

| Path | Service |
|---|---|
| `/api/(.*)`, `/healthz`, `/docs`, `/redoc`, `/openapi.json` | backend |
| `/`, `/app`, `/app/(.*)`, `/assets/(.*)` | frontend (`/app*` falls back to `index.html`) |
| `/([A-Za-z0-9_-]{3,32})` (short codes: no dots, no slashes) | backend |
| everything else (`/favicon.svg`, …) | frontend |

`/app` is listed before the short-code rule (`app` is a reserved alias). `index.html`, `/` and
`/app*` are served with `Cache-Control: no-cache`; hashed `/assets/*` are immutable for a year.
`.vercelignore` keeps tests, results, scripts, Docker/nginx files and docs out of the upload.

**Domains on Vercel.** Short links resolve only on the `BASE_URL` host and Vercel's own
`*.vercel.app` aliases of the project, so any other name that should work for short links must
redirect to the primary host instead of serving the app itself. A plain second host would serve the
SPA and the API but answer `404` for every short link.

| Host | Role |
|---|---|
| `s.bibektripathy.com` | primary host (`BASE_URL`); serves everything |
| `shrt.bibektripathy.com` | configured on Vercel (2026-12-10) as a `308` redirect to `s.bibektripathy.com`, keeping path and query, so `shrt.bibektripathy.com/abc` goes to `s.bibektripathy.com/abc`. Its DNS is meant to be a Cloudflare CNAME `shrt` pointing at the same Vercel target as `s`, set to **DNS only (grey cloud)** so Vercel can issue the certificate |
| `urlshortener-azure-sigma.vercel.app` | Vercel's own alias; resolves short links as an alias of the primary domain |
| `shrtdev.bibektripathy.com` | the dev website, on the `urlshortener-dev` project (see [Two projects](#two-projects-production-and-dev)). Its own `BASE_URL` and database; its Cloudflare CNAME is configured (DNS only) |

This describes the Vercel configuration; it does not claim the DNS record is live.

**Setup**

1. Import the repo into Vercel (root directory = repository root; `vercel.json` selects the
   services, so no framework preset is needed).
2. Add **Neon Postgres** from the Vercel Marketplace. It sets `DATABASE_URL` (pooled, PgBouncer)
   and `DATABASE_URL_UNPOOLED` (direct). Make sure both are available to the **build** too.
3. Set the env vars below and deploy.

| Var | Required | |
|---|---|---|
| `DATABASE_URL` | yes (Neon) | pooled URL used at runtime. `postgres://…?sslmode=require&channel_binding=require` is accepted as is |
| `DATABASE_URL_UNPOOLED` | recommended (Neon) | direct URL used for migrations |
| `SECRET_KEY` | yes | `openssl rand -base64 48`; same value for every environment that shares the DB |
| `BASE_URL` | yes | your public URL, e.g. `https://sho.rt`. Defaults to `https://$VERCEL_PROJECT_PRODUCTION_URL` if unset. Keep it identical in every deployment that shares a database (a changed host renames the primary domain) |
| `COOKIE_SECURE` | – | already `true` by default; keep it |
| `CORS_ORIGINS` | only for a cross-origin frontend | the SPA and the API share one origin on Vercel |
| `REDIS_URL` | optional | e.g. Upstash Redis from the Vercel Marketplace (`rediss://…`) |
| `CUSTOM_DOMAIN_TARGET` | for custom domains | `cname.vercel-dns.com` |
| `CRON_SECRET` | for the threat-feed cron | long random string (`openssl rand -hex 32`); Vercel Cron sends it as `Authorization: Bearer …`. Without it the daily cron gets `404` and nothing is rescanned |
| `URLHAUS_AUTH_KEY` | for URLhaus scanning | free abuse.ch Auth-Key (keyless downloads answer `410 Gone`); without it the URLhaus list is never refreshed (logged once) |
| `SAFE_BROWSING_API_KEY` | optional | Google Safe Browsing v4 Lookup API (non-commercial use only) |
| `VERCEL_API_TOKEN` | for custom domains | access token for the account/team that owns the project (it can manage the project's domains); switches on auto-attach, see below. `VERCEL_PROJECT_ID` is set by Vercel automatically |
| `VERCEL_TEAM_ID` | team-owned project | `team_…`, sent as `?teamId=`; without it verification fails with `502` |
| `RESEND_API_KEY` | for email (M8) | real email for verification, reset and notices; without it the console sender is used and verification is not required. See [M8 rollout notes](#m8-rollout-notes) and the [config table](#configuration-backend-env-vars) |
| `EMAIL_FROM` | with `RESEND_API_KEY` | an address on your Resend-verified domain, e.g. `Shrt <no-reply@example.com>`. See [M8 rollout notes](#m8-rollout-notes) |
| `ADMIN_EMAILS` | for moderation (M8) | comma-separated; set it the **same** in Preview and Production. See [M8 rollout notes](#m8-rollout-notes) |

What changes automatically when `VERCEL` is set (each can be overridden with its env var):

- **Database**: `postgres://` / `postgresql://` URLs are rewritten to `postgresql+asyncpg://`;
  `sslmode` becomes asyncpg's `ssl`, `channel_binding` is dropped (asyncpg authenticates with
  SCRAM without channel binding, which Neon accepts). A Neon `-pooler` host (or `DB_PGBOUNCER=true`,
  or `?pgbouncer=true`) disables asyncpg's prepared statement caches, as PgBouncer transaction
  pooling requires. `DB_POOL=null` (NullPool): no idle connections are kept per function instance.
- **Migrations** run at **build time**, not on cold starts (`RUN_MIGRATIONS_ON_STARTUP=false`,
  `AUTO_CREATE_TABLES=false`). The backend's build script (`[tool.vercel.scripts] build` in
  `backend/pyproject.toml` → `python -m app.vercel_build`) runs `alembic upgrade head` over
  `DATABASE_URL_UNPOOLED` (else `POSTGRES_URL_NON_POOLING`, else `DATABASE_URL`). A failing
  migration fails the build. If **no database URL is visible at build time**, the build prints a
  `WARNING … migrations were NOT run` line and still succeeds; set `MIGRATIONS_REQUIRED=true` to
  fail it instead, or `SKIP_BUILD_MIGRATIONS=true` to skip on purpose (both flags accept `1`, `true`,
  `yes` or `on`). A SQLite URL is treated the same way: nothing to migrate, and an error only with
  `MIGRATIONS_REQUIRED`. Preview deployments migrate
  whatever database their environment points at (Neon's integration can give each preview its own
  branch). **Manual fallback** (from your machine, with the direct URL):

  ```bash
  cd backend && DATABASE_URL="<DATABASE_URL_UNPOOLED>" uv run python -m app.init_db --force
  ```

- **Clicks**: `CLICK_MODE=direct`. There is no long-lived flusher on serverless, so each redirect
  records its click as a Starlette background task after the response is sent (click row + counter
  bump in one transaction; bots stored but not counted). Docker keeps the buffered mode.
- **Hosts**: redirects also resolve on the deployment's `VERCEL_URL`, `VERCEL_BRANCH_URL` and
  `VERCEL_PROJECT_PRODUCTION_URL` hosts, as aliases of the primary domain (so previews and
  `*.vercel.app` work). They are not custom domains: Caddy's `allowed` endpoint does not accept them.
- **Client IP** for login rate limits comes from Vercel's `X-Real-IP` header.

**Custom domains on Vercel.** Set `CUSTOM_DOMAIN_TARGET=cname.vercel-dns.com` so the domains page
asks users for that CNAME (or an A record sharing its address). The app's DNS check proves the
user controls the name, but Vercel serves a hostname only once it has been **added to the Vercel
project**. With `VERCEL_API_TOKEN` set, the app does that itself (`app/vercel_domains.py`). Once
the DNS check passes, `POST /api/v1/domains/{id}/verify` adds the name to the project through the
Vercel REST API and asks Vercel to verify it if needed. The domain is marked verified only after
Vercel accepts it.
`VERCEL_API_TOKEN` is an access token (Account Settings → Tokens) scoped to the account or team
that owns the project. It can manage the project's domains, so store it as a sensitive variable.
The app never logs it. A team-owned project also needs `VERCEL_TEAM_ID` (`team_…`, sent as
`?teamId=`); without it the API can't find the project and verification fails with `502`.
`VERCEL_PROJECT_ID` is a system variable that Vercel sets on every deployment, so the token alone
switches the feature on. Docker deploys leave it off. When Vercel says no, the domain stays
unverified and the response says why:
- `422`: Vercel wants one more TXT record proving ownership. This usually means the name or its
  apex is already used by another Vercel account. The message names the record (e.g.
  `TXT _vercel.example.com = vc-domain-verify=…`); add it and click Verify again.
- `409`: the name is attached to another Vercel project. Remove it there first.
- `502`: Vercel couldn't be reached or refused the call (bad token, team id, rate limit, outage).
  The function log has the status and Vercel's error code.

Deleting a **verified** domain removes it from the project after the `204` has been sent, as a
background task. A failure there is logged and not shown to the user, and Vercel keeps routing
the name to the app until someone removes it in the dashboard. **Unverified domains are never
detached.** Registering a hostname proves nothing, so if deleting an unverified row called the
API, anyone could register a name the operator attached by hand (say `www.` of the main site)
and delete it to knock it off the project. Only a passed DNS check makes a name ours to remove.
The primary host and its `*.vercel.app` aliases are never detached either. A name that passed
the DNS check but is still waiting for Vercel's TXT record stays on the project as a pending
entry, which Vercel doesn't serve, even if the user then deletes it. Remove it in the dashboard
if needed.

**Previews** of the dev project get that project's own `VERCEL_PROJECT_ID` and attach domains to the dev project. The production project builds only `main`, so it has no previews.
Set `VERCEL_API_TOKEN` on each project that serves custom domains, the dev project included. A deployment without it would mark
domains verified without attaching them.

**Backfill.** Domains verified before this feature were attached by hand. To check them or attach
them all, run this from your machine (Project Settings → General shows the project id):

```bash
cd backend   # team-owned project: also set VERCEL_TEAM_ID="team_…"
DATABASE_URL="…" VERCEL_API_TOKEN="…" VERCEL_PROJECT_ID="prj_…" \
  uv run python -m app.vercel_domains --backfill --dry-run   # read-only report
# then run the same command without --dry-run to attach
```

It prints one line per verified custom domain and exits with `1` if any failed. It never changes
`verified_at`, because a domain attached by hand may be serving links right now. The
`/api/v1/domains/allowed` endpoint stays for Caddy on-demand TLS in self-hosted deploys.

**Rolling out M7 (passwords, click limits, threat flags) on a shared database.** Previews
and production used the same Postgres and Redis (before the dev project existed), so a preview build ran the migrations. So
between pushing the M7 branch and merging it, the old production code serves traffic from the
migrated database:
- Migration 0006 is additive, so the old code keeps working: it never reads the new columns,
  and its INSERTs get `uses = 0` from the server default.
- The old code does **not** know about passwords, click limits or flags. A link given a
  password or a limit **through a preview** is a plain link on production until the merge
  deploys. Test with throwaway links. For the same reason, an Instant Rollback to a pre-M7
  deployment switches every password, limit and flag off until you roll forward again.
- Old production edits and deletes only drop the old `l:` cache keys. A preview that served
  a production link has cached it under `l2:`, and that entry can be out of date after an
  old-production edit until its TTL (`CACHE_TTL_SECONDS`, 1 h) runs out. Wait an hour after
  the last preview visit before merging, or delete the `l2:*` keys once after the merge
  deploys (Upstash console: `SCAN 0 MATCH l2:* COUNT 1000`, then `DEL` the keys it lists).
  The cache refills itself from the database.

**Limitations without Redis.** The link cache and the rate limits fall back to in-memory, so they
are per function instance: limits are approximate and an edited/deleted link can be served from
another instance's cache for up to `CACHE_TTL_SECONDS` (default 1 h; lower it if that matters).
Add Upstash Redis from the Vercel Marketplace and set `REDIS_URL` to share them. Services are in
beta. This configuration is deployed: production (https://s.bibektripathy.com, release v0.2.4 from `main`)
runs on Vercel. Production deploys from `main`, the Vercel project's production branch (a Vercel project
setting, not something stored in this repository). Pushes to `dev` deploy the dev website, which has its own database (no Redis); see [Two projects](#two-projects-production-and-dev).

## Privacy and data collected

The public privacy notice is at `/app/privacy`. This section says the same thing for people reading
the code or running their own copy. Keep the two in step when collection changes.

**Click records.** Each redirect adds one `clicks` row:
- the time, and the referrer **domain** only (never the full Referer URL);
- a coarse device, browser and OS, worked out in memory from the User-Agent. The User-Agent string is not stored;
- the `?src=` tag, if the link was opened with one;
- no IP address, and no cookies are set on redirects.

Bots are recorded as `bot` but not counted in the totals. Clicks are kept while the link exists: a
soft delete keeps them (the code answers `410`), and deleting a custom domain with `delete_links=true`
erases its links and their clicks.

**IP addresses.** Rate limits keep counters in memory or in Redis, in windows from 1 minute to 1 hour,
and never write them to the database. An abuse report keeps only a keyed HMAC of the network bucket
([abuse reports](#abuse-reports-and-moderation-d)). Vercel's platform logs include IP addresses; the app
cannot change that.

**Accounts.** The email address, an Argon2 password hash, and timestamps. The TOTP secret is stored
encrypted. API keys are stored as a hash only, and the full key is shown once. The email address is
also used as a rate-limit key on login and password-reset requests, held only for the rate-limit
window. There is no self-service account deletion yet.

**Cookies and local storage.**
- `shrt_session`: the login session, httpOnly, 7 days.
- `shrt_mfa`: the two-step login cookie for 2FA, 5 minutes, sent only to `/api/v1/auth/login`.
- `localStorage` key `shrt-theme`: the light or dark theme choice.
- No analytics, no third-party scripts and no third-party fonts.

**Third parties.**
- Google Safe Browsing receives the destination URL of a link when it is created (singly or in bulk) or edited, and in the scheduled rescan.
- The URLhaus feed is downloaded. Nothing about users is sent to it.
- Resend receives the email address and the message of each account email.
- The Vercel API receives custom domain hostnames when you add, verify or remove one.

**Self-hosting caveat.** The Docker frontend's nginx writes a `combined` access log
(`frontend/nginx.conf`). For each redirect it records the client IP, the full Referer and the
User-Agent. The app itself never stores these. Operators who want their deployment to match the privacy
page should change that log format so it leaves those fields out, or turn the access log off.

## Configuration (backend env vars)

The backend reads these from the process environment and from a `.env` file in the directory it is
started from (docker compose reads the `.env` next to `docker-compose.yml` and passes the ones it
lists on to the API; see the note under [Docker Compose details](#docker-compose-details): most rows
below need adding to the `api` service to take effect in Docker). Blank values of the optional keys count as unset.

| Var | Default | |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./dev.db` | `postgresql+asyncpg://…` in prod; `postgres://` / `postgresql://` and libpq params (`sslmode`, `channel_binding`) are accepted too |
| `DATABASE_URL_UNPOOLED` | – | direct (non-PgBouncer) URL used for migrations when set; it takes precedence over `DATABASE_URL` for migrations |
| `DB_PGBOUNCER` | auto | `true` disables asyncpg statement caches (auto: Neon `-pooler` host or `?pgbouncer=true`) |
| `DB_POOL` | `queue` (`null` on Vercel) | `null` = NullPool, no connections kept between requests |
| `REDIS_URL` | – | unset → an in-process LRU cache, and in-process rate limiters, click buffer and threat-refresh lock (each process on its own) |
| `BASE_URL` | `http://localhost:8000` | used to build `short_url`; its host is the primary domain (redirects only resolve on it and on verified custom domains) |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | JSON list of explicit origins (`*` rejected: credentials are allowed) |
| `CODE_LENGTH` | `7` | base62 → 3.5×10¹² codes |
| `MAX_URL_LENGTH` | `2048` | longest accepted target URL |
| `CACHE_TTL_SECONDS` | `3600` | link cache entry lifetime (also bounds how long another instance can serve a stale entry; without Redis and with several instances, `MEMORY_CACHE_TTL_MULTI_SECONDS` applies) |
| `CACHE_MAX_ITEMS` | `10000` | size of the in-process LRU cache (used without `REDIS_URL`) |
| `WORKERS` | `1` | worker processes of this deployment (Docker sets `4` for `uvicorn --workers`). The app reads it only to decide the cache TTL: with no `REDIS_URL` and `WORKERS` above 1, the short TTL applies |
| `MEMORY_CACHE_TTL_MULTI_SECONDS` | `5` | TTL of the in-process redirect cache when several instances may run without Redis (`VERCEL` set, or `WORKERS` above 1). Must be positive; a bad value fails at startup |
| `RATE_LIMIT_PER_MINUTE` | `30` | per user: link create, bulk (one unit per valid item), edits **whose body includes `url`**, and domain and key creation (shared across workers via Redis). Deletes and reads are not limited. API-key calls are charged to the key's bucket **and** the owner's, so the total per user stays within this budget |
| `SECRET_KEY` | random (dev only, logs a warning) | signs the session JWTs (the key itself); HKDF derives separate keys from it for the TOTP seed encryption, the 2FA-pending cookie and the report IP hash; **required** by docker compose. Set the same value on every worker and every deployment sharing the database |
| `SESSION_DAYS` | `7` | session cookie / JWT lifetime |
| `COOKIE_SECURE` | `true` | `Secure` flag on the session cookie; set `false` only for plain-HTTP dev on a non-localhost host |
| `UNLOCK_LINK_RATE_LIMIT_PER_MINUTE` | `30` | password-unlock attempts per link, from any client, on top of the per-client part of the password-unlock budget (`LOGIN_RATE_LIMIT_PER_MINUTE`). Must be positive |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | `10` | login, register, login second step, 2FA enable / disable and change-password attempts (per IP and per email / user), and password-unlock attempts (per client network and link) |
| `AUTO_CREATE_TABLES` | `true` (`false` on Vercel) | `create_all` on startup (dev/tests); `false` in Docker, where migrations run instead |
| `RUN_MIGRATIONS_ON_STARTUP` | `true` (`false` on Vercel) | whether `python -m app.init_db` (the Docker entrypoint) migrates; `--force` overrides |
| `CLICK_MODE` | `buffered` (`direct` on Vercel) | `direct`: each redirect writes its click after the response |
| `CLICK_FLUSH_SECONDS` | `2` | how often buffered clicks are written to the DB |
| `CLICK_EVENTS_MAX` | `100000` | cap of the Redis click-event list (`clicks:events:id`). Past it the oldest per-click events are dropped and counted; `links.clicks` totals stay exact. Must match the redirector's `CLICK_EVENTS_MAX`. Must be positive; a bad value fails at startup |
| `CUSTOM_DOMAIN_TARGET` | `BASE_URL` host | the host custom domains must CNAME to. There is no automatic Vercel default: set `cname.vercel-dns.com` yourself on Vercel |
| `DNS_TIMEOUT_SECONDS` | `5` | per-lookup timeout for domain verification |
| `HTTP_TIMEOUT_SECONDS` | `10` | outbound HTTP (threat feeds, Safe Browsing, Vercel API, Resend; each Resend attempt, up to 3 per email) |
| `URLHAUS_AUTH_KEY` | – | abuse.ch Auth-Key; without it the URLhaus feed is skipped |
| `URLHAUS_FEED_URL` | `https://urlhaus-api.abuse.ch/v2/files/exports/{auth_key}/urls_recent.txt` | plain-text URL list; `{auth_key}` is replaced by the key; must be `https` (redirects too) |
| `SAFE_BROWSING_API_KEY` | – | Google Safe Browsing v4 Lookup API; unset = not used |
| `THREAT_REFRESH_HOURS` | `6` | Docker: feed refresh + rescan interval (one worker per interval via a Redis lock); `0` or negative = off; ignored on Vercel (daily cron instead) |
| `CRON_SECRET` | – | bearer secret for `GET /api/v1/internal/threats/refresh`; unset = `404`, wrong token = `401` |
| `VERCEL_API_TOKEN` | – | attach verified custom domains to the Vercel project (with `VERCEL_PROJECT_ID`); never logged |
| `VERCEL_PROJECT_ID` | set by Vercel | the project to attach domains to (`prj_…`); set it by hand only for the backfill CLI |
| `VERCEL_TEAM_ID` | – | for team-owned projects (`?teamId=`) |
| `RESEND_API_KEY` | – | Resend API key. With `EMAIL_FROM` it turns real email on (verification, password reset, notices); without either, a console sender logs one line per message (kind, recipient domain, subject) and nothing is delivered. Never logged |
| `EMAIL_FROM` | – | From address, e.g. `Shrt <no-reply@example.com>`. A key without it logs a warning and falls back to the console sender |
| `REQUIRE_VERIFIED_EMAIL` | auto | unset: verification is required only when a real sender is configured (so a deployment that cannot send mail never locks users out). `true` / `false` forces it |
| `LOG_EMAIL_BODIES` | `false` | development only: the console sender then logs full message text, including working verify / reset links |
| `EMAIL_RATE_LIMIT_PER_HOUR` | `5` | forgot-password and resend-verification, per IP and per email / user |
| `REPORT_RATE_LIMIT_PER_HOUR` | `10` | public abuse reports per client network |
| `ADMIN_EMAILS` | – | comma-separated, case-insensitive. Admin rights are decided **live on every request** from the current value (`backend/app/admins.py`): the address must be listed, verified where verification is required, and the admin area also needs 2FA. Nothing is written to `users.is_admin` any more, so removing an address revokes access at once. Set it the same in Preview and Production (they share one database) |
| `METRICS_TOKEN` | – | set to expose Prometheus `/metrics` behind `Authorization: Bearer <token>`; never registered on Vercel |
| `LOG_LEVEL` | `INFO` | log level of the structured JSON logs |
| `TOTP_ISSUER` | `urlShortener` | the label an authenticator app shows for the account |
| `VERCEL`, `VERCEL_URL`, `VERCEL_BRANCH_URL`, `VERCEL_PROJECT_PRODUCTION_URL` | set by Vercel | read-only system variables: they switch on the serverless defaults above and let preview hosts serve the primary domain's redirects. Do not set them yourself |

### Other variables

Not backend settings fields, but part of running the project.

| Var | Where | Default | What it does |
|---|---|---|---|
| `POSTGRES_URL_NON_POOLING` | Vercel build step (`python -m app.vercel_build`) | – | Second choice for the migration URL: `DATABASE_URL_UNPOOLED`, then `POSTGRES_URL_NON_POOLING`, then `DATABASE_URL`; the first non-empty one wins. Read straight from the environment during the build |
| `MIGRATIONS_REQUIRED` | Vercel build step | off | Truthy (`1`, `true`, `yes`, `on`): fail the build when no database URL is visible or the URL is SQLite, instead of warning and continuing. Production sets it to `true` |
| `SKIP_BUILD_MIGRATIONS` | Vercel build step | off | Truthy: skip the build-time migration on purpose (the documented escape hatch for previews) |
| `PROMETHEUS_MULTIPROC_DIR` | backend image / metrics | `/tmp/prometheus` in the Docker image | Directory for multi-process Prometheus metric files. It must be set before the app imports `prometheus_client`; the container start command empties and recreates it |
| `WORKERS` | Docker (image and compose) | `4` | Number of uvicorn worker processes. The app also reads it (default `1`, see the [configuration table](#configuration-backend-env-vars)) |
| `PORT` | compose | `8080` | The published port of `web` |
| `POSTGRES_PASSWORD` | compose | none, required | Password of the `shrt` database user |
| `VITE_API_BASE` | frontend build (`frontend/Dockerfile` build arg, or the environment of `npm run build`) | empty (same origin) | Prefix for every API call, the CSV export link and the QR URL; a trailing slash is stripped. Needed only when the SPA is hosted on a different origin from the API (then also set `CORS_ORIGINS`) |
| `LISTEN_ADDR`, `API_URL`, `REDIS_URL`, `REDIS_TIMEOUT` | Go redirector | `:8080`, `http://localhost:8000`, `redis://localhost:6379/0`, `100ms` | See [Go redirector](#go-redirector). Compose sets `API_URL` and `REDIS_URL` for the containers |
| `SHRT_API_KEY`, `SHRT_BASE_URL`, `XDG_CONFIG_HOME` | CLI | – | See [Command-line tool](#command-line-tool-c) |

## Project docs

| File | What it is |
|---|---|
| `CURRENT_PLAN.md` | The current state and plan: what is merged, what runs in production, the build order and decisions for each milestone, the rollback rule, and the process to follow for every step. The active source of truth for what happens next |
| `CHECKLIST.md` | One checkbox list per milestone (M0a, M0b, M1a, M1b, M2 to M8, the deploy and the Resend hardening), including the manual checks still open |
| `results/DEVLOG.md` | The failure log: for every test failure hit during development, the test, the error, the root cause and the fix. The repository's rules require an entry here before a failing test is fixed |
| `PLAN.md` | The original v0.1 plan (goals, stack, API sketch, rules). Kept for history and partly stale: it lists Alembic as future work and has no milestone list |
| `results/SUMMARY.md` and `results/*.xml`, `results/*.json` | The test reports written by `./scripts/run_tests.sh` and committed with the code |
| `results/BENCHMARK.md` | Load-test results (before and after the Go redirector, and CPU per redirect), written by the benchmark scripts |
| `CLAUDE.md` | Rules for AI coding agents and contributors working in the repository (commit authorship and how work is split) |
| `cli/README.md` | A short CLI README that points to the [CLI section](#command-line-tool-c) here |
| `testdata/` | JSON test vectors shared by the Python and Go tests, and by the Python and frontend (vitest) tests for the reserved aliases |

## Versions and releases

- **`v0.1`** is the first prototype, before accounts. `main` held it until v0.2.2.
- **`v0.2.1`** is M8 plus the Resend delivery hardening (commit `48ebddb`). It was production before v0.2.2.
- **`v0.2.2`** was production before v0.2.3 (commit `400375a`). It contains:
  - everything in v0.2.1;
  - the README rewrite that documents every feature;
  - the `shrt.bibektripathy.com` 308 redirect to `s.bibektripathy.com`, configured on Vercel (DNS is live and the certificate was issued on 2026-12-10);
  - the Bulk page fix: the frontend reserved-alias list includes `metrics`, kept in sync with the backend by the shared `testdata/reserved_aliases.json` check;
  - version strings bumped to `0.2.2` in `backend/pyproject.toml`, `backend/uv.lock`, `frontend/package.json` and `package-lock.json`, and in the FastAPI app (`info.version` in `/openapi.json`).
- **`v0.2.3`** was production before v0.2.4 (commit `c5017e7`). It contains:
  - everything in v0.2.2;
  - the privacy notice: the `/app/privacy` page, the "Privacy" links in the public footer and the logged-in sidebar, the data-collection hint under the shorten box and on Home, and the note on LinkStats;
  - the README "Privacy and data collected" section, including the nginx self-hosting caveat;
  - the dev project docs: the separate dev Vercel project `urlshortener-dev` (shrtdev.bibektripathy.com) with its own Neon database and no Redis;
  - version strings bumped to `0.2.3` in `backend/pyproject.toml`, `backend/uv.lock`, `frontend/package.json` and `package-lock.json`, and in the FastAPI app (`info.version` in `/openapi.json`).
- **`v0.2.4`** is the current production release, on `main`. It contains:
  - everything in v0.2.3;
  - the security and robustness fixes from the 2026-12-15 bug list: the short in-process cache TTL when several instances run without Redis (`MEMORY_CACHE_TTL_MULTI_SECONDS`), a global per-link password-unlock budget (`UNLOCK_LINK_RATE_LIMIT_PER_MINUTE`), target URL validation, revocable sessions (migration `0008`), and the capped Redis click-event list (`CLICK_EVENTS_MAX`);
  - the dedup cleanup, a refactor with no behaviour change;
  - link passwords must be at least 8 characters for new links (up to 128); links with 4–7 character passwords still unlock;
  - the "log out everywhere" wording now says it does not revoke API keys;
  - session generation (migration `0009`, `users.session_gen`): "log out everywhere", enabling 2FA, password change and password reset bump it, so same-second cookies are rejected;
  - version strings bumped to `0.2.4` in `backend/pyproject.toml`, `backend/uv.lock`, `frontend/package.json` and `package-lock.json`, and in the FastAPI app (`info.version` in `/openapi.json`).
- **Release workflow.** Development happens on `dev`. A push to `dev` deploys the dev website, `shrtdev.bibektripathy.com` (project `urlshortener-dev`, see [Two projects](#two-projects-production-and-dev)). A release:
  1. bumps the version on `dev`;
  2. fast-forwards `main` to `dev`;
  3. tags `vX.Y.Z` on `main`.

  Production deploys from `main`. The Vercel project's production branch must be `main` (Settings → Environments → Production → Branch Tracking); this is the intended setting.
- **Version strings.** The code's version strings match the current release (`0.2.4`). Bump them with each release, in the files listed above, so `/openapi.json` and the package files do not disagree with the tag.
- CLI releases are separate: a pushed tag `cli/vX.Y.Z` publishes the `shrt` binaries.
- Rollback uses **Instant Rollback only**, never a rebuild of an older release. Schema compatibility matters: once the database is at the newest migration (currently `0009`), roll production back only with Vercel's Instant Rollback (see the [M8 rollout notes](#m8-rollout-notes)).

## License

There is no `LICENSE` file in this repository, so no open-source license is granted. Ask the owner before reusing the code.
