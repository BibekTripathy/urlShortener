# shrt — URL shortener

Fast, minimal URL shortener. FastAPI backend and React frontend, fully separated and talking only through a REST API.

## Test results

<!-- TESTS:START -->
_Last run: 2026-12-02 05:05 UTC_

| Suite | Tests | Passed | Failed | Time | Status |
|---|---|---|---|---|---|
| Backend (pytest) | 169 | 169 | 0 | 8.06s | ✅ pass |
| Frontend (vitest) | 51 | 51 | 0 | 3.25s | ✅ pass |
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
| `POST` | `/api/v1/links` | cookie + CSRF | body `{url, alias?, expires_in_days?}` → `201` link owned by you |
| `GET` | `/api/v1/links?limit=20&offset=0` | cookie | `{items, total}`: your links, newest first, `limit` ≤ 100 |
| `GET` | `/api/v1/links/{code}` | cookie | link info and click count; `404` unless you own it |
| `PATCH` | `/api/v1/links/{code}` | cookie + CSRF | body `{url?, expires_at?}` (at least one) → `200` updated link. Omitted fields stay unchanged; `expires_at: null` = never expires. Same URL checks as create; `expires_at` must be in the future (≤ 3650 days); the code can't change (unknown fields → `422`); `404` unless you own it |
| `DELETE` | `/api/v1/links/{code}` | cookie + CSRF | soft delete → `204`; `404` unless you own it. See below |
| `GET` | `/api/v1/links/{code}/stats?days=7` | cookie | click analytics for the last `days` (7, 30 or 90; other values `422`); `404` unless you own it. See below |
| `GET` | `/api/v1/links/{code}/qr?format=svg&size=256` | cookie | QR code of `short_url?src=qr`; `format` `svg` (default, `image/svg+xml`) or `png` (`image/png`), `size` 64–2048 px (default 256); `422` otherwise, `404` unless you own it. `Cache-Control: private, max-age=3600` |
| `GET` | `/{code}` | public | `302` to target · `404` unknown · `410` expired or deleted. Optional `?src=` tag (e.g. `?src=newsletter`) is recorded as the click's source |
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

## Using the app

| Page | What it does |
|---|---|
| `/` | Shorten form when logged in (with a "just created" list); otherwise a prompt to log in or register |
| `/app/register` | Email + password (8–128 chars, typed twice). Validated client-side; a taken email shows "An account with this email already exists." On success you are logged in and sent to the dashboard |
| `/app/login` | Email + password. Wrong credentials show "Invalid email or password."; rate limiting shows the API message. On success you land on the dashboard (or the page that sent you to login) with a "Logged in as …" notice |
| `/app/dashboard` | Your links from `GET /api/v1/links`, 20 per page with Previous/Next, plus search (code or URL) and sort (newest, oldest, most or fewest clicks) applied to the loaded page. Each row has a **Stats** link, a **QR** toggle that opens a QR preview with **Download SVG** / **Download PNG** buttons, **Edit** (dialog: destination URL, expiry date or "never expires") and **Delete** (confirmation dialog) |
| `/app/links/:code` | Stats for one of your links: all-time clicks, a 7 / 30 / 90 day range toggle (kept in the URL as `?days=`), the period total, an inline SVG line chart of clicks per day (no chart library) and breakdowns by referrer, source, device, browser and OS, plus a QR preview with SVG / PNG downloads (1024 px), and the same **Edit** / **Delete** buttons (after a delete you're sent back to the dashboard). Someone else's or a deleted link shows "Link not found." |

- **Session state:** on startup the app calls `GET /api/v1/auth/me`; the header then shows **Log in / Register**, or your email, a Dashboard link and **Log out**.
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
is stamped `0001` and upgraded; a dev DB built by `create_all` is stamped `head` if `links` has
`deleted_at`, `0003` and upgraded if it has `clicks` but no `deleted_at` (pre-M4), or `0002` and upgraded
if it only has `users` (pre-analytics).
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
| `BASE_URL` | `http://localhost:8000` | used to build `short_url` |
| `CORS_ORIGINS` | `["http://localhost:5173"]` | JSON list of explicit origins (`*` rejected: credentials are allowed) |
| `CODE_LENGTH` | `7` | base62 → 3.5×10¹² codes |
| `RATE_LIMIT_PER_MINUTE` | `30` | link creations per user (shared across workers via Redis) |
| `SECRET_KEY` | random (dev only, logs a warning) | signs session JWTs; **required** by docker compose. Set the same value on every worker |
| `SESSION_DAYS` | `7` | session cookie / JWT lifetime |
| `COOKIE_SECURE` | `true` | `Secure` flag on the session cookie; set `false` only for plain-HTTP dev on a non-localhost host |
| `LOGIN_RATE_LIMIT_PER_MINUTE` | `10` | login and register attempts, per IP and per email |
| `AUTO_CREATE_TABLES` | `true` | `create_all` on startup (dev/tests); `false` in Docker, where migrations run instead |
| `CLICK_FLUSH_SECONDS` | `2` | how often buffered clicks are written to the DB |
