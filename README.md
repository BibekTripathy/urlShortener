# shrt — URL shortener

Fast, minimal URL shortener. FastAPI backend and React frontend, fully separated and talking only through a REST API.

## Test results

<!-- TESTS:START -->
_Last run: 2026-12-02 04:50 UTC_

| Suite | Tests | Passed | Failed | Time | Status |
|---|---|---|---|---|---|
| Backend (pytest) | 90 | 90 | 0 | 4.11s | ✅ pass |
| Frontend (vitest) | 31 | 31 | 0 | 1.58s | ✅ pass |
<!-- TESTS:END -->

Full report: [results/SUMMARY.md](results/SUMMARY.md) · regenerate with `./scripts/run_tests.sh` · CI runs the same script on every push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Performance

Redirects run at ~4,100 req/s with 0 errors on a single machine (client and server sharing the CPU), about 85% of a no-op endpoint. Details: [results/BENCHMARK.md](results/BENCHMARK.md) · rerun with `backend/.venv/bin/python scripts/bench.py` against a running stack.

How the hot path stays fast:
- **Redis cache** for code → URL lookups; Postgres is only hit on a cache miss.
- **Buffered click counting:** a redirect does one Redis `HINCRBY`; a background task writes totals to Postgres in batches every 2s (atomic `RENAME` hand-off, so no click is lost or double-counted across workers; flushed on shutdown too).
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
| `GET` | `/{code}` | public | `302` to target · `404` unknown · `410` expired |
| `GET` | `/healthz` | public | liveness |

Interactive docs at `/docs`. Errors: `401` not logged in, `403` missing CSRF header, `409` alias/email taken,
`422` invalid input, `429` rate limited. Emails are stored stripped and lower-cased; passwords are hashed
with Argon2. Links created before accounts existed (v0.1) have no owner: they still redirect, but no one can
view or manage them. Login and register are rate-limited per IP **and** per email.

## Using the app

| Page | What it does |
|---|---|
| `/` | Shorten form when logged in (with a "just created" list); otherwise a prompt to log in or register |
| `/app/register` | Email + password (8–128 chars, typed twice). Validated client-side; a taken email shows "An account with this email already exists." On success you are logged in and sent to the dashboard |
| `/app/login` | Email + password. Wrong credentials show "Invalid email or password."; rate limiting shows the API message. On success you land on the dashboard (or the page that sent you to login) with a "Logged in as …" notice |
| `/app/dashboard` | Your links from `GET /api/v1/links`, 20 per page with Previous/Next, plus search (code or URL) and sort (newest, oldest, most or fewest clicks) applied to the loaded page |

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
is stamped `0001` and upgraded; a dev DB built by `create_all` (with `users`) is stamped `head`.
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
