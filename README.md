# shrt — URL shortener

Fast, minimal URL shortener. FastAPI backend and React frontend, fully separated and talking only through a REST API.

## Test results

<!-- TESTS:START -->
_Last run: 2026-12-02 05:35 UTC_

| Suite | Tests | Passed | Failed | Time | Status |
|---|---|---|---|---|---|
| Backend (pytest) | 232 | 232 | 0 | 19.54s | ✅ pass |
| Frontend (vitest) | 80 | 80 | 0 | 7.18s | ✅ pass |
<!-- TESTS:END -->

Full report: [results/SUMMARY.md](results/SUMMARY.md) · regenerate with `./scripts/run_tests.sh` · CI runs the same script on every push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Performance

Redirects run at ~4,100 req/s with 0 errors on a single machine (client and server sharing the CPU), about 85% of a no-op endpoint. Details: [results/BENCHMARK.md](results/BENCHMARK.md) · rerun with `backend/.venv/bin/python scripts/bench.py` against a running stack.

How the hot path stays fast:
- **Redis cache** for code → URL lookups; Postgres is only hit on a cache miss.
- **Buffered click recording:** a redirect only appends a small click event (one Redis `MULTI`: `RPUSH` the event + `HINCRBY` the pending counter) and returns. A background task drains the buffer every 2s and, in one DB transaction, bulk-inserts the `clicks` analytics rows and bumps each link's `links.clicks` counter once (the drain is a single `MULTI`, so no click is lost or double-counted across workers; flushed on shutdown too).
- **nginx keeps a keepalive pool to the API.** Without it, load testing exhausted ephemeral ports and ~40% of requests returned 502.

## Architecture

```
browser ──► nginx (web)
             ├─ /, /app, /app/*, /assets/* → static React build (SPA)
             └─ /api/*, /{code}, /docs     → FastAPI (api) ──► Redis (hot redirects)
                                                         └──► PostgreSQL (users, links)
```

- **Routing:** nginx sends every `/[A-Za-z0-9_-]{3,32}` path to the API as a short code, so all frontend pages live under `/app/*` (client-side routing with `react-router` v7; `/app` redirects to `/`, unknown pages show a "not found" page). nginx matches `location = /app` and `location ^~ /app/` (not a bare `^~ /app`, which would also catch codes like `/apple`) and serves `index.html` with `Cache-Control: no-cache`. The alias `app` is therefore reserved (case-insensitive), like `api` and `docs`.

- **Backend** (`backend/`): Python 3.14, FastAPI, SQLAlchemy 2 async, Postgres / SQLite, Redis / in-memory LRU cache.
- **Frontend** (`frontend/`): Vite, React 19, TypeScript, plain CSS with the Catppuccin Latte/Mocha palettes (follows system theme).
- Redirects are `302` + `no-store` so browsers don't cache them and every click reaches the server.

## API (v1)

Creating and viewing links requires an account. Sessions are a JWT (HS256, `sub` + `exp`)
in the cookie `shrt_session` (httpOnly, `SameSite=Lax`, `Path=/`, `Secure` unless
`COOKIE_SECURE=false`). **CSRF:** every cookie-authenticated `POST`/`PATCH`/`PUT`/`DELETE`
must send `X-Requested-With: XMLHttpRequest`, otherwise `403`.

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/v1/auth/register` | – | body `{email, password}` (8–128 chars) → `201` user + session cookie · `409` email taken |
| `POST` | `/api/v1/auth/login` | – | body `{email, password}` → `200` user + cookie · `401` "invalid email or password" (same for unknown email) |
| `POST` | `/api/v1/auth/logout` | cookie | `204`, clears the cookie |
| `GET` | `/api/v1/auth/me` | cookie | current user · `401` if not logged in |
| `POST` | `/api/v1/links` | cookie + CSRF | body `{url, alias?, expires_in_days?, domain_id?}` → `201` link owned by you. `domain_id` = one of your **verified** custom domains (`404` if not yours, `422` if unverified); omitted = the primary host. Links carry `domain_id`, `domain` (hostname) and `short_url` on that host |
| `GET` | `/api/v1/links?limit=20&offset=0` | cookie | `{items, total}`: your links, newest first, `limit` ≤ 100 |
| `POST` | `/api/v1/links/bulk` | cookie + CSRF | body `{items: [{url, alias?, expires_in_days?, domain_id?}, …]}` with 1–100 items (else `422`) → always `200` `{results: [{index, ok, link?, error?: {status, detail}}], created, failed}` in input order. See below |
| `GET` | `/api/v1/links/export.csv` | cookie | CSV download (`Content-Disposition: attachment`) of all your non-deleted links: `short_url, code, domain, url, clicks, created_at, expires_at`. See below |
| `GET` | `/api/v1/links/{code}` | cookie | link info and click count; `404` unless you own it. All `/links/{code}…` endpoints take an optional `?domain_id=`; it is required (`409` without it) only if you own the same code on several domains |
| `PATCH` | `/api/v1/links/{code}` | cookie + CSRF | body `{url?, expires_at?}` (at least one) → `200` updated link. Omitted fields stay unchanged; `expires_at: null` = never expires. Same URL checks as create; `expires_at` must be in the future (≤ 3650 days); the code can't change (unknown fields → `422`); `404` unless you own it |
| `DELETE` | `/api/v1/links/{code}` | cookie + CSRF | soft delete → `204`; `404` unless you own it. See below |
| `GET` | `/api/v1/links/{code}/stats?days=7` | cookie | click analytics for the last `days` (7, 30 or 90; other values `422`); `404` unless you own it. See below |
| `GET` | `/api/v1/links/{code}/qr?format=svg&size=256` | cookie | QR code of `short_url?src=qr`; `format` `svg` (default, `image/svg+xml`) or `png` (`image/png`), `size` 64–2048 px (default 256); `422` otherwise, `404` unless you own it. `Cache-Control: private, max-age=3600` |
| `GET` | `/api/v1/domains` | cookie | `{primary: {id, hostname}, items: [...]}`: your custom domains with their DNS records (`txt_name`, `txt_value`, `cname_target`) and `verified` |
| `POST` | `/api/v1/domains` | cookie + CSRF | body `{hostname}` → `201` unverified domain with its verification token · `422` invalid hostname · `409` already registered |
| `POST` | `/api/v1/domains/{id}/verify` | cookie + CSRF | checks DNS → `200` verified domain · `422` with what is missing · `404` unless you own it |
| `DELETE` | `/api/v1/domains/{id}?delete_links=false` | cookie + CSRF | `204` · `409` while it still has links, unless `delete_links=true` (then its links and their clicks are deleted permanently) |
| `GET` | `/api/v1/domains/allowed?domain=` | public | `200` if the host is the primary host or a verified custom domain, else `404` (for Caddy on-demand TLS) |
| `GET` | `/{code}` | public | `302` to target · `404` unknown (or unknown / unverified host) · `410` expired or deleted. Resolved by `Host` header + code. Optional `?src=` tag (e.g. `?src=newsletter`) is recorded as the click's source |
| `GET` | `/healthz` | public | liveness |

Interactive docs at `/docs`. Errors: `401` not logged in, `403` missing CSRF header, `409` alias/email taken,
`422` invalid input, `429` rate limited. Emails are stored stripped and lower-cased; passwords are hashed
with Argon2. Links created before accounts existed (v0.1) have no owner: they still redirect, but no one can
view or manage them. Login and register are rate-limited per IP **and** per email.

### Click analytics

Every redirect is stored as a `clicks` row: time, referrer **host** (e.g. `t.co`, from the `Referer`
header), `?src=` tag (letters, digits, `.`, `_`, `-`; lower-cased; max 64), and the user agent reduced by a
small built-in parser (`backend/app/useragent.py`) to a device (`desktop`, `mobile`, `tablet`, `bot`, or
`other` for non-browser clients like curl), browser and OS. No IP address, full user agent, country or
visitor id is stored. Crawlers and link-preview fetchers (Googlebot, Slackbot, Twitterbot,
facebookexternalhit, WhatsApp, headless Chrome, …) are recorded as `bot` but never added to the click
count. Rows are written by the background flusher, so stats lag redirects by up to `CLICK_FLUSH_SECONDS`.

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
`Cache-Control: private` (browser cache only, never shared proxies).

### Editing and deleting

Both `PATCH` and `DELETE` drop the code from the redirect cache, so the change applies to the very next
redirect (with Redis across all workers; the in-process cache only covers the worker that handled the
request, other workers catch up within `CACHE_TTL_SECONDS`). Deleting is a soft delete
(`links.deleted_at`): the link disappears from the list, info, stats and QR endpoints (`404`), its
redirect answers `410 Gone` (the redirect caches a tombstone, so cached hits are `410` too), and the code
stays reserved, so creating a link with that alias returns `409`.

### Bulk creation and CSV export

`POST /api/v1/links/bulk` runs the single-create logic (validation, domain ownership/verification,
loop check, alias conflicts) for each item. Each insert runs in its own **SAVEPOINT**
(`session.begin_nested()`), so a failing item only undoes itself; the batch is committed once at the
end. Each result carries the status the single endpoint would have returned (`422` invalid item,
`404`/`422` bad `domain_id`, `409` alias taken, including an alias repeated earlier in the same batch
or held by a deleted link).

**Rate limit:** every item that passes schema validation costs one unit of the same per-user budget as
`POST /api/v1/links` (`RATE_LIMIT_PER_MINUTE`, default 30). The batch is never rejected as a whole: once
the budget runs out, that item and every later valid item get `{status: 429, detail: "rate limit
exceeded"}` and the earlier items are still created, so a client can resubmit just the `429` rows a
minute later. Items rejected by schema validation (`422`) are free, as they are for the single endpoint.

On SQLite, pysqlite/aiosqlite start transactions lazily, which breaks savepoints; `app/db.py` applies
SQLAlchemy's documented fix (driver autocommit off, explicit `BEGIN` on the engine's `begin` event).

`GET /api/v1/links/export.csv` streams your links (keyset pages of 500, its own DB session) through the
`csv` module, so commas, quotes and newlines are quoted properly. Cells starting with `=`, `+`, `-`, `@`,
tab or CR are prefixed with `'` so spreadsheet apps don't run them as formulas (an alias like `-cmd`
exports as `'-cmd`). Both routes are declared before `/links/{code}` so they aren't taken for codes.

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
`404`. Cache keys are `host:code` (Redis `l:host:code`), so hosts never share entries; edit/delete
invalidate the link's own host key, deleting a domain drops all of its keys. Buffered clicks are keyed by
link id. On a custom domain `/` redirects to `BASE_URL`, and `/api/*`, `/app*`, `/docs`, `/redoc` and
`/openapi.json` return `404` (only short codes are served there); unknown hosts, e.g. an internal name
used by a proxy, still reach the API. The redirect-loop check rejects target URLs on the primary host or
any verified custom domain.

**The primary domain** is the `domains` row with no owner. Migration `0005` seeds it from `BASE_URL` as
seen at migration time (fallback `localhost`) and assigns every existing link to it; at every startup the
app reconciles that row with the current `BASE_URL` (renaming it if `BASE_URL` changed, so existing links
follow), and refuses to start if the new host is registered as someone's custom domain. Downgrading below
`0005` is refused while links on custom domains exist.

**TLS.** With Caddy in front, use on-demand TLS and ask the API before issuing a certificate:
`on_demand_tls { ask http://api:8000/api/v1/domains/allowed }`, and route custom hosts straight to the
API (all their paths are redirects).

## Using the app

| Page | What it does |
|---|---|
| `/` | Shorten form when logged in (with a "just created" list); otherwise a prompt to log in or register. If you have verified custom domains, a **Domain** picker appears (default: the primary host; unverified domains are not offered) and the chosen one is sent as `domain_id` |
| `/app/register` | Email + password (8–128 chars, typed twice). Validated client-side; a taken email shows "An account with this email already exists." On success you are logged in and sent to the dashboard |
| `/app/login` | Email + password. Wrong credentials show "Invalid email or password."; rate limiting shows the API message. On success you land on the dashboard (or the page that sent you to login) with a "Logged in as …" notice |
| `/app/dashboard` | Your links from `GET /api/v1/links`, 20 per page with Previous/Next, plus search (code or URL) and sort (newest, oldest, most or fewest clicks) applied to the loaded page. Each row has a **Stats** link, a **QR** toggle that opens a QR preview with **Download SVG** / **Download PNG** buttons, **Edit** (dialog: destination URL, expiry date or "never expires") and **Delete** (confirmation dialog). **Export CSV** downloads all your links from `/api/v1/links/export.csv`. The short URL shows the link's domain; Stats, Edit, Delete and QR pass the link's `domain_id`, so a code you own on several domains always hits the right link |
| `/app/links/:code` | Stats for one of your links: all-time clicks, a 7 / 30 / 90 day range toggle (kept in the URL as `?days=`), the period total, an inline SVG line chart of clicks per day (no chart library) and breakdowns by referrer, source, device, browser and OS, plus a QR preview with SVG / PNG downloads (1024 px), and the same **Edit** / **Delete** buttons (after a delete you're sent back to the dashboard). Someone else's or a deleted link shows "Link not found." Takes `?domain_id=` (set by the dashboard) and keeps it when the range changes |
| `/app/bulk` | Bulk create (linked as **Bulk** in the header): paste URLs one per line, or upload a CSV `url[,alias,expires_in_days]` (header row optional, quoted fields and extra columns handled), plus the same **Domain** picker as the shorten form. A preview table flags bad URLs, aliases, days, aliases repeated in the batch and rows past 100; only valid rows are sent. After submitting, a per-row results table shows each short URL or the server's error, with **Download results CSV** (generated in the browser, same formula guard) |
| `/app/domains` | Your custom domains (linked as **Domains** in the header): add a hostname, see each one's status (**Verified** / **Not verified**). Unverified domains show the two DNS records to create, with copy buttons: `TXT _shrt-verify.<host>` = the token and `CNAME <host>` → the service host. **Verify** runs the DNS check and shows the server's message (e.g. which record is missing) on failure. **Delete** asks for confirmation; if the domain still has links, a second warning says they will be **permanently** deleted (with their clicks) and only then calls `DELETE …?delete_links=true` |

- **Session state:** on startup the app calls `GET /api/v1/auth/me`; the header then shows **Log in / Register**, or your email, Dashboard, Bulk and Domains links and **Log out**.
- **API client** (`frontend/src/api.ts`): every request uses `credentials: 'include'` so the httpOnly session cookie is sent, and every non-GET request adds `X-Requested-With: XMLHttpRequest` (the backend's CSRF check). A `401` from any authenticated call clears the session and redirects to `/app/login` ("Please log in to continue."); `/auth/me` and `/auth/login` handle their own `401`s.
- Links are no longer kept in `localStorage`; the dashboard is the list of your links.

## Local development

No system packages needed beyond `uv`, `node`/`npm` and (for deployment) Docker.

```bash
# backend → http://localhost:8000
cd backend && uv sync && .venv/bin/uvicorn app.main:app --reload

# frontend → http://localhost:5173 (proxies /api to :8000; same origin, so the session cookie just works)
cd frontend && npm install && npm run dev
```

### Database migrations

Schema changes are managed with Alembic (`backend/alembic.ini`, `backend/migrations/`).
The URL comes from `DATABASE_URL` (app settings).

```bash
cd backend
.venv/bin/python -m app.init_db          # upgrade to head (waits for the DB, stamps old DBs)
.venv/bin/alembic upgrade head           # or plain alembic
.venv/bin/alembic revision --autogenerate -m "describe change"   # new migration
```

`app.init_db` stamps databases created before migrations existed: a v0.1 DB (only `links`)
is stamped `0001` and upgraded; a dev DB built by `create_all` is stamped `head` if it has `domains`,
`0004` and upgraded if `links` has `deleted_at` but there is no `domains` table (pre-M5), `0003` and
upgraded if it has `clicks` but no `deleted_at` (pre-M4), or `0002` and upgraded if it only has `users`
(pre-analytics).
In dev/tests `AUTO_CREATE_TABLES=true` still creates tables directly with `create_all`.

## Deploy

```bash
cp .env.example .env     # set POSTGRES_PASSWORD, SECRET_KEY and BASE_URL (your public domain)
docker compose up -d --build
```

The API container runs `python -m app.init_db` (Alembic `upgrade head`) before starting the workers.
The app is served on `PORT` (default 8080). Put it behind a TLS-terminating proxy (Caddy, Traefik, Cloudflare) on any VPS.

## Configuration (backend env vars)

| Var | Default | |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./dev.db` | `postgresql+asyncpg://…` in prod |
| `REDIS_URL` | – | unset → in-process LRU cache |
| `BASE_URL` | `http://localhost:8000` | used to build `short_url`; its host is the primary domain (redirects only resolve on it and on verified custom domains) |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | JSON list of explicit origins (`*` rejected: credentials are allowed) |
| `CODE_LENGTH` | `7` | base62 → 3.5×10¹² codes |
| `RATE_LIMIT_PER_MINUTE` | `30` | link creations per user (shared across workers via Redis) |
| `SECRET_KEY` | random (dev only, logs a warning) | signs session JWTs; **required** by docker compose. Set the same value on every worker |
| `SESSION_DAYS` | `7` | session cookie / JWT lifetime |
| `COOKIE_SECURE` | `true` | `Secure` flag on the session cookie; set `false` only for plain-HTTP dev on a non-localhost host |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | `10` | login and register attempts, per IP and per email |
| `AUTO_CREATE_TABLES` | `true` | `create_all` on startup (dev/tests); `false` in Docker, where migrations run instead |
| `CLICK_FLUSH_SECONDS` | `2` | how often buffered clicks are written to the DB |
| `CUSTOM_DOMAIN_TARGET` | `BASE_URL` host | the host custom domains must CNAME to |
| `DNS_TIMEOUT_SECONDS` | `5` | per-lookup timeout for domain verification |
