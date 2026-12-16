# Dev log

Test failures hit during development: test, error, root cause, then the fix.

## M0a — Migrations + cache delete

### tests/test_migrations.py::test_init_db_stamps_v01_db
- Error: `RuntimeError: asyncio.run() cannot be called from a running event loop`
- Root cause: the test is `async` (it awaits `migrate`) but builds the v0.1 DB by calling
  `command.upgrade(cfg, "0001")` directly; `migrations/env.py` calls `asyncio.run()`, which
  cannot run inside pytest-asyncio's running loop (same lesson as init_db).
- Fix: run the setup upgrade via `await asyncio.to_thread(command.upgrade, ...)`, mirroring
  `init_db`. Suite green (45 passed).

## M1a — Accounts backend

No test failures during this step (90 backend, 11 frontend passing).
Migrations verified on a temporary local PostgreSQL (Docker daemon unavailable):
`upgrade head` → `downgrade base` → `upgrade head`, plus `downgrade 0001` → `upgrade head`;
`alembic check` reports no drift and a v0.1 row survives the upgrade with `owner_id = NULL`.

## M1b — Accounts frontend

### src/App.test.tsx > redirects to login when creating a link returns 401; src/auth.test.tsx > header > shows the email and a logout button when logged in
- Error: `TestingLibraryElementError: Found multiple elements with the role "link" and name "Register"`
- Root cause: test ambiguity, not an app bug. After the redirect/logout the login page is shown, and its
  footer ("No account yet? Register") has a second "Register" link next to the header's.

### src/auth.test.tsx > login page > logs in, redirects to the dashboard and updates the header; register page > registers and lands on the dashboard
- Error: `Unable to find an element with the text: Logged in as me@example.com.` (and `/Account created/`)
- Root cause: real bug. `auth.login()` calls `setUser(u)` before the page's `navigate(..., { state: { flash } })`
  runs; the re-render hits the page's "already logged in" guard (`<Navigate to="/app/dashboard" replace />`)
  first, so the user lands on the dashboard without the success message.
- Fix (Register ambiguity): scope the assertions to the header via `within(getByRole('navigation', { name: 'Account' }))`.
- Fix (flash race): Login/Register no longer `navigate()` after `await`; they set the flash message in state
  before calling the API and the existing logged-in guard redirects with `state: { flash }` (Login keeps the
  `from` target). Suite green (31 frontend tests).

## M2 — Click analytics

### tests/test_analytics.py::test_stats_aggregation_and_zero_fill
- Error: `422 {"type":"literal_error","loc":["query","days"],"msg":"Input should be 7, 30 or 90","input":"7"}`
- Root cause: real bug. `days: Literal[7, 30, 90]` — pydantic v2 validates int literals strictly,
  so the query-string value `"7"` never equals the int `7` (no lax str→int coercion for `Literal`).

### tests/test_analytics.py::test_parse_ua[HeadlessChrome UA]
- Error: `('bot', 'Other', 'Linux') != ('bot', 'Chrome', 'Linux')`
- Root cause: real (minor) parser bug. The Chrome pattern `\bChrome/` has no word boundary inside
  `HeadlessChrome/`, so headless Chrome fell through to "Other".
- Fix (days 422): the query parameter is `Literal["7", "30", "90"]` (still an enum in OpenAPI, still 422
  for anything else) and is converted with `int()` before aggregating.
- Fix (HeadlessChrome): Chrome pattern is `Chrome/` without the leading `\b`. Backend green (127 passed).

No other failures (127 backend, 37 frontend passing). Verified on a temporary local PostgreSQL with the
server time zone set to `America/New_York`: `upgrade head` → `downgrade 0002` → `upgrade head`,
`compare_metadata` reports no drift, a redirect + flush writes the click row, and `by_day` buckets a
02:00 UTC click on the UTC day (the `date(timezone('UTC', ts))` GROUP BY works with asyncpg).

## M3 — QR codes

No test failures. (One `ruff check` finding in the new test file, an unused `# noqa: E731`, and an oxlint
`only-export-components` warning for a helper exported from `QrCode.tsx`; both fixed before the run.)
142 backend and 40 frontend tests passing; `ruff check`, `npm run lint` and `npm run build` clean.

## M4 — Edit / delete

No test failures. Added `test_edit_delete.py` (owner/anonymous/CSRF checks, edit applied to the next
redirect after priming the cache, 410 on a cached link after delete plus the tombstone hit, alias reuse
409, validation incl. empty body, past/too-far `expires_at`, loop URL and an immutable `code`, Redis
cache path) and 0003↔0004 / pre-M4 stamping migration tests; frontend `LinkActions.test.tsx` (dashboard
and stats page: edit PATCH updates the row, delete removes it / navigates to the dashboard, cancel and
Escape send nothing). 169 backend and 51 frontend tests passing; `ruff check`, `npm run lint` and
`npm run build` clean.

## M5a — Custom domains (backend)

### tests/test_migrations.py::test_init_db_fresh_and_idempotent
- Error: `sqlite3.IntegrityError: NOT NULL constraint failed: links.domain_id`
- Root cause: test fixture, not the code. The test inserts a raw `links` row after `upgrade
  head` without a `domain_id`; since 0005 every link must belong to a domain (NOT NULL), which
  is the intended schema.
- Fix: the test inserts its row with the seeded primary domain's id
  (`SELECT … id FROM domains WHERE owner_id IS NULL`).

### tests/test_domains.py::test_add_and_list_domain
- Error: `'created_at': '2026-12-02T05:15:08.293257' != '2026-12-02T05:15:08.293257Z'` (GET list vs POST)
- Root cause: real (cosmetic) inconsistency. SQLite drops tzinfo, so a domain read back from
  the DB has a naive `created_at` while the POST response serialized the in-memory aware value.

### tests/test_domains.py::test_same_code_on_two_domains
- Error: `assert (3, 2) == (2, 1)` (pending clicks for the custom vs primary `promo` link)
- Root cause: test bug. The earlier `Location` assertions in the same test already performed one
  redirect on each host, so the expected counts were one short; attribution per link is correct.
- Fix (created_at): `DomainOut` values go through `as_utc()` (naive → UTC), so POST and GET agree.
- Fix (click counts): expectations corrected to (3, 2) with a comment; stats/list totals likewise.
  Backend green (221 passed).

Notes: the primary host is seeded by 0005 from `BASE_URL` at migration time and reconciled with the
current `BASE_URL` at every startup; `/links/{code}…` endpoints take `?domain_id=` and return 409 when a
code is ambiguous across the user's domains; clicks are buffered by link id (new Redis keys
`clicks:*:id`). Verified on a temporary local PostgreSQL: 0004 → 0005 seeds the host and backfills
`domain_id`, `compare_metadata` has no drift, downgrade is refused while custom-domain links exist and
otherwise restores the unique `ix_links_code` with links/clicks intact; the app creates the same alias on
two hosts and resolves each by `Host`.

## M5b — Custom domains (frontend)

### src/components/LinkActions.test.tsx › deleting from the stats page navigates to the dashboard
- Error: `TestingLibraryElementError: Found multiple elements with the role "status"` at
  `screen.getByRole('status')` (the "Deleted abc." notice and "Loading links…").
- Root cause: pre-existing race in the test, not the code. `findByRole('heading', /My links/)`
  resolves as soon as the dashboard renders, before `GET /links` resolves, so "Loading links…"
  (also `role="status"`) can still be on screen. It is timing-dependent: with the M5b changes
  stashed it also failed 2 of 3 isolated runs.
- Fix: the test waits for the notice itself (`findByText('Deleted abc.')` with `role="status"`)
  instead of asserting the single status element synchronously.

### src/pages/Domains.test.tsx (6 domains-page tests: lists, add, verify success/failure, delete, cancel)
- Error: `TestingLibraryElementError: Found multiple elements with the text: go.example.com`
- Root cause: test bug. An unverified domain's hostname appears twice on purpose: in the row
  heading and as the CNAME record's name in the DNS table, so `findByText(hostname)` is ambiguous.
- Fix: the tests find the row by its heading (`findByText(hostname, { selector: 'strong' })`)
  and scope record checks to the row / DNS table. 66 frontend tests green.

Notes: `/app/domains` page (add, DNS records with copy buttons, verify with the server's message,
two-step delete ending in `?delete_links=true`), a domain picker in the shorten form (primary +
verified only, hidden otherwise), and `domain_id` threaded through every `/links/{code}…` call from the
dashboard and stats page (rows keyed by domain + code). 221 backend and 66 frontend tests passing;
`ruff check`, `npm run lint` and `npm run build` clean.

## M6 — Bulk creation

### tests/test_bulk.py::test_bulk_rate_limit_counts_each_item
- Error: `assert [True, False, True, False, ...] == [True, False, True, True, False, False, False]`
  (item 3 got 429 one item early).
- Root cause: test bug. The "schema-invalid" filler items used `{"url": "bad"}`, but `LinkCreate`
  only requires a non-empty string; URL format is checked by `validate_url` after the item has
  been charged, so each "bad" item used one unit of budget (as designed: only items that fail
  schema validation are free).
- Fix: the free filler items are now genuinely schema-invalid (`{"url": ""}` and a bad alias);
  the documented rule (validation errors are free, everything that reaches the DB is charged) stays.

Notes: `POST /links/bulk` reuses the single-create path (`new_link`) with each insert in a SAVEPOINT
and one commit at the end; SQLite gets SQLAlchemy's pysqlite savepoint workaround in `app/db.py`
(the existing suite stayed green with it). Rate limit: each schema-valid item costs one unit of the
per-user create budget; once exhausted the remaining valid items get 429 and earlier ones are kept.
Export streams keyset pages from its own session with a `'` formula guard. Bulk, API, domain and
edit/delete suites also verified on a temporary local PostgreSQL (110 passed). Frontend `/app/bulk`
page with CSV parser, preview validation, results table and client-side results CSV; dashboard
Export CSV link. 232 backend and 80 frontend tests passing; ruff, oxlint and build clean.

## Vercel — single-project deploy (frontend + API)

### tests/test_vercel.py::test_direct_mode_writes_click_after_response
- Error: `assert ['bot', 'other'] == ['bot', 'desktop']`.
- Root cause: test bug. The human user agent used in the test (`Mozilla/5.0 Firefox/130.0`)
  names no OS/platform, so `parse_ua` classifies the device as `other`, not `desktop`. Direct
  mode itself wrote both rows and counted only the human click, as intended.
- Fix: the test uses a full desktop Firefox UA (`X11; Linux x86_64`); `tests/test_vercel.py` green.

Notes: one Vercel project with two services (`vercel.json`): Vite SPA + FastAPI function, rewrites
reproducing the nginx routing (short-code rule after `/app`). Serverless defaults only when
`VERCEL` is set: asyncpg-normalised DB URL (`postgres://`, `sslmode`/`channel_binding`), PgBouncer
mode for Neon `-pooler` hosts, NullPool, direct click writes via BackgroundTasks, migrations in the
backend build step (`app.vercel_build`, unpooled URL; warns and continues without a DB URL), Vercel
hosts as primary-domain aliases, `X-Real-IP` for login limits. Verified with a local `vercel build`
(cached CLI 65.0.0, fake local project link, no login) and against a temporary local PostgreSQL:
build-time migration to 0005, then redirects on the alias hosts with direct click rows (bot not
counted). 261 backend and 80 frontend tests passing; ruff, oxlint and build clean.

## Vercel — intermittent backend failure (verification run, 2026-12-02)

- Test: unknown at the time. One full `pytest -q` run after commit ccadb45 reported `1 failed, 260 passed`; only the summary line was printed, so the name was lost.
- Root cause (found in M8 bug fix 1, by reproduction): environment leak. The run happened during the Vercel verification (local `vercel build`, temporary PostgreSQL), when the shell exported Vercel/Neon variables. Several tests build `Settings(...)` directly (not through `make_settings`), and `Settings` also reads the process environment and `.env`, so:
  - `DATABASE_URL_UNPOOLED` (or `POSTGRES_URL_NON_POOLING`) set -> `tests/test_vercel.py::test_migration_url_prefers_unpooled` fails (`assert 'postgres://u...localhost:5432/x' == 'postgres://n...'`), exactly 1 failure, rest green;
  - `VERCEL_URL` / `VERCEL_PROJECT_PRODUCTION_URL` set -> `test_vercel.py::test_vercel_env_vars` fails, exactly 1 failure;
  - `VERCEL=1` (or `CLICK_MODE`, `AUTO_CREATE_TABLES`...) set -> 60 failed + 245 errors (no tables created, direct click mode).
  Not leaking (full suite green): `DATABASE_URL`, `REDIS_URL`, `BASE_URL`, `SECRET_KEY`.
- Ruled out: UTC midnight (the failing run was ~18:00 UTC, 23:30 IST); click flush / background tasks (ASGITransport waits for them); timing: on a clean environment 52 targeted runs (8 timing-sensitive files, 4 in parallel), 20 full-suite runs and, after the fix, 10 full-suite runs pinned to one core with 3 CPU burners were all green. Reproduced only through the environment (one full run per variable set: `DATABASE_URL_UNPOOLED` 1 failed, `VERCEL_URL`+`VERCEL_PROJECT_PRODUCTION_URL` 1 failed, `VERCEL=1` or `CLICK_MODE`/`AUTO_CREATE_TABLES` 60 failed + 245 errors; `DATABASE_URL`, `REDIS_URL`, `BASE_URL`, `SECRET_KEY` harmless).
- Fix: `tests/conftest.py` autouse fixture `_hermetic_settings_env` removes every Settings variable (and the Vercel/Neon aliases) from the environment and disables `.env` for each test. Regression test `tests/test_hermetic_env.py` exports the hostile variables and checks `Settings()` ignores them.
- After the fix: with all of those variables plus a `backend/.env` (VERCEL=1, CODE_LENGTH=3) present, the full suite passes (742 tests); 10 stressed runs green.
- Instrumentation: `scripts/run_tests.sh` now passes `-rf`, so a failure names its test even if only the summary is kept.
- Status: RESOLVED (M8 bug fix 1); was not a timing flake.

## UI redesign — sidebar layout, dashboard stats

### src/App.test.tsx > Home (logged in) (6 tests); src/auth.test.tsx > header > shows the email and a logout button when logged in; src/pages/Dashboard.test.tsx > lists my links from the API; src/pages/Domains.test.tsx > shorten form domain picker (2 tests)
- Error: `Unable to find ... role "button" and name "Shorten"` / `Unable to find a label "Long URL"` / `Unable to find an element with the text: 3 clicks` / `unmocked request: GET /api/v1/links`
- Root cause: expected test drift, not an app bug. The create form moved from `/` to the top of the dashboard (`/` now redirects there when logged in), the button is now "Create" and the options toggle "More options", clicks are a table cell instead of "N clicks", and the dashboard fetches `GET /api/v1/links`, which these tests did not mock.
- Fix: tests now open `/app/dashboard` with a `GET /api/v1/links` mock, use the "Create" / "More options" names and read clicks from the table cell. Added tests for stat cards, sidebar active state, mobile menu toggle, landing and the `/` redirect.

### src/auth.test.tsx > header / sidebar > shows the email and a logout button when logged in (after the update above)
- Error: `Unable to find an element with the text: You have been logged out.`
- Root cause: real bug exposed by the redesign. Logging out from the dashboard cleared the session, and the dashboard's own "not logged in" redirect (with the "Please log in to continue" notice) raced the header's navigate to `/app/login`, so the "logged out" message was lost.
- Fix: the shell now navigates to the login page (with the logged-out state) from an effect that runs after the page's redirect, once the session is cleared. Suite green (261 backend, 88 frontend).

## M7 foundation — link columns, threat_urls, migration 0006, cache v2

### tests/test_redis.py::test_redis_cache_roundtrip, ::test_redis_cache_delete, ::test_redis_cache_delete_prefix; tests/test_units.py::test_cache_serialization_roundtrip
- Error: `AttributeError: 'tuple' object has no attribute 'url'`
- Root cause: expected test drift. The cache value is now the `CachedLink` NamedTuple and `_dump`
  reads its named fields (`entry.url`, `entry.flagged`, …); these tests still pass bare 3-tuples
  `("https://x", exp, 3)` to `set` / `_dump`.

### tests/test_redis.py::test_app_with_redis; tests/test_domains.py::test_redis_cache_keys_per_host
- Error: `assert None is not None` at `redis.get(f"l:sho.rt:{code}")` / `redis.get(f"l:{HOST}:promo")`
- Root cause: expected test drift. Cache v2 lives under the new `l2:` prefix on purpose (the
  previous release, still running against the same Redis during a deploy, can't parse the new
  JSON object), so nothing is written under `l:` any more.

### tests/test_migrations.py::test_init_db_stamps_head_for_current_dev_db
- Error: `AssertionError: assert 'stamped 0005, upgraded' == 'stamped head'`
- Root cause: expected. A create_all dev DB with `domains` but no `threat_urls` is now a pre-M7
  DB, so `init_db` stamps it 0005 and upgrades (0006 adds the columns). The test's hand-built
  "current" DB predates 0006.

### tests/test_m7_foundation.py::test_flag_beats_password, ::test_protected_and_limited_links_never_plain_redirect
- Error: `assert (404 == 403 …)` and `assert 422 == 201` on link creation.
- Root cause: test bug. The aliases `fp` and `pw` are two characters; aliases need 3–32
  (`ALIAS_RE`), so creation failed with 422 and the redirect then 404'd.
- Fix: aliases `flp` / `pwd`. The second test now asserts only the foundation guarantee (a
  protected link never redirects to its target without an unlock); limited-link behaviour is
  feature B's to test.

Notes: all failures above were expected drift from the deliberate format change, plus one test
typo; no app bug. Verified on a temporary local PostgreSQL 16: `upgrade 0005` → a link row →
`upgrade head` (with `SET LOCAL lock_timeout`) → an INSERT shaped exactly like the previous
release's (no M7 columns) succeeds with `uses = 0` → `compare_metadata` reports no drift →
`downgrade 0005` keeps both links and drops `threat_urls` → `upgrade head` again. Redirect logic
moved from `main.py` into `resolve.py` + `redirect.py` (GET `/{code}`, included last) with hook
calls into `threats.py` / `protect.py` stubs that never redirect a flagged / protected / limited
link; `main.py` only gained explicit hook calls (threat check in create/edit/bulk, background
task, Vercel attach/detach). 285 backend and 98 frontend tests passing; ruff, oxlint, tsc and
build clean.

## M7 A — Malicious-URL scanning

### tests/test_threats.py::test_cron_endpoint_requires_the_bearer_secret[headers6]
- Error: `UnicodeEncodeError: 'ascii' codec can't encode character '\xfc'` inside httpx's
  `_normalize_header_value`, before any request was sent.
- Root cause: test bug. httpx encodes `str` header values as ASCII, so the case
  `Authorization: Bearer ünïcödé` never reached the app. The case matters: with `str`
  arguments `hmac.compare_digest` raises `TypeError` for non-ASCII text (a 500), which is
  why the endpoint compares UTF-8 bytes.

### tests/test_threats.py::test_failed_source_never_unflags_its_own_flags
- Error: `assert summary["unflagged"] == 1` → `0 == 1` in the last step.
- Root cause: test sequencing, not the app. Step 3 (re-flag the URLhaus link) cleared the
  Safe Browsing failure but left `sb_matches` empty, so Safe Browsing answered "clean" and
  the phish link was (correctly) unflagged already in step 3; step 4 had nothing left to
  unflag.
- Fix (bearer): the case sends `b"Bearer ünïcödé"` (raw bytes reach the app; still 401).
- Fix (sequencing): step 3 keeps the Safe Browsing match so the phish link stays flagged,
  and asserts it; step 4 then clears it while the URLhaus download fails.

### tests/test_threats.py::test_background_loop_runs_after_startup
- Error: `sqlalchemy.exc.OperationalError: (sqlite3.OperationalError) database is locked`
  on `INSERT INTO users` (the test's `login_as`).
- Root cause: test setup. With the startup delay patched to 0 the loop's refresh
  transaction (DELETE + INSERT into `threat_urls`) runs at the same moment as the test
  registering its user. Two SQLite deferred transactions that both want to write deadlock,
  and SQLite answers one with BUSY immediately (no busy-timeout wait). This is specific
  to SQLite. On Postgres both writes simply go through (different tables, row locks).
- Fix: that test uses an anonymous client (no registration), so the loop is the only writer.

Notes: the three failures were test bugs; no app bug. Built `threat_feeds.py` (pure:
`normalize_url`, `url_hash`, `parse_feed`, `fetch_urlhaus_feed` with key-in-path + `Auth-Key`
header, 50 MB streamed cap and https-only manual redirects, `safe_browsing_batch`) and
`threats.py` (fail-open `scan_urls` / `check_target`, atomic URLhaus refresh, the rescan with
compare-and-set and post-commit cache invalidation, the cron endpoint, the Redis-locked Docker
loop, the "link disabled" page), the daily `crons` entry in `vercel.json` and `FlagBadge`. No
migration and no schema change (uses 0006's `threat_urls` / `flagged_at` / `flag_reason`); the
cache is only written through the existing Cache API (deletes). All outbound HTTP in tests is
an `httpx.MockTransport`; caplog tests assert the keys never reach a log line or the summary.
New tests: 57 in `test_threats_feeds.py` and 47 in `test_threats.py` (backend 389 passing in
total), 6 in `FlagBadge.test.tsx` (frontend 104). `ruff`, `oxlint`, `tsc -b` and `npm run build`
are clean. Not verifiable from the sandbox: the exact URLhaus export filename (configurable via
`URLHAUS_FEED_URL`) and that the cron reaches the backend service once deployed (check with
`vercel crons ls` / "Run" in the dashboard).

## M7 B — Password-protected and max-click links

### tests/test_protect.py::test_other_content_types_are_415, ::test_cache_entry_stays_limited_after_exhaustion
- Error: `AssertionError: {"detail":[{… "msg":"Value error, alias must be 3-32 chars …","input":"ct"}]}`
  / `"input":"lc"`, `assert 422 == 201` in the `create()` helper.
- Root cause: test bug (the same one the foundation hit): the aliases `ct` and `lc` are two
  characters, `ALIAS_RE` needs 3–32, so the link was never created.
- Fix: aliases `ctype` / `lcache`. `test_protect.py` green (26 passed).

No frontend test failures.

Notes: `protect.py` implements the unlock form (GET), the `POST /{code}` unlock (hand-parsed
urlencoded body with a streamed 4 KB cap, per IP + link rate limit charged before Argon2, hash and
URL read from the DB row, stale cache entries sent back through GET) and the max-clicks
reservation: one conditional `UPDATE … RETURNING url`, the first statement of its own
transaction. Link-preview bots get a neutral page on limited links. Frontend: password / max
clicks in the create form and the edit dialog, lock and "3/5 uses" badges. 311 backend tests
(26 new) and 130 frontend tests (32 new); ruff, oxlint, tsc and build clean. The concurrency
tests (20 parallel visits of a `max_clicks` 1 or 5 link, 20 parallel unlocks of a password +
one-time link) were run 5× in a row without a failure. To check they would catch a race, the
reservation was temporarily swapped (scratch script, not committed) for a read-then-write
version: 19 of 20 visits got through on SQLite, 20 of 20 on PostgreSQL; `SELECT` then `UPDATE`
in one transaction gave 13 of 20 on PostgreSQL and `database is locked` on 14 of 20 requests on
SQLite, which is why the `UPDATE` comes first. Verified on a temporary local PostgreSQL 16 by
running all of `test_protect.py` against it (a scratch pytest plugin pointing `make_settings` at
Postgres, fresh schema per test): 26 passed, exactly one use spent per one-time link. No schema
change or migration was needed (0006 already has `password_hash`, `max_clicks`, `uses`).

## M7 C — Go redirect service

### CI docker smoke test (new step) — "first redirect is a cache miss" could never fail
- Error: none reported, which was the problem. Found while reviewing the new smoke steps: the
  check `! grep -qi '^x-served-by:' <<<"$h1"` runs under `bash -e`, and bash ignores errexit
  for a command negated with `!`, so the step passed whatever the response said (my first local
  smoke run used the same line).
- Root cause: test bug (shell semantics), not an app bug.
- Fix: `test "$(grep -ci '^x-served-by:' <<<"$h1")" = 0`, which does fail the step. Re-ran the
  smoke steps against the stack: the first redirect has no `X-Served-By` (Python answered the
  miss), the second has it.

Notes: built `redirector/`, a Go 1.24 service (net/http, httputil.ReverseProxy,
go-redis v9.22, tests on miniredis) that serves `GET /{code}` for live plain links from the
`l2:` cache and proxies everything else to FastAPI; Docker only (Vercel unchanged). Parity
with Python is enforced by shared vectors in `testdata/` (59 user agents, 44 hosts, 63
src/referrer cases, 20 Location quotings, 17 cache entries, the click event JSON and Python's
whitespace set), run by both `go test` and `tests/test_shared_vectors.py` (the UA table moved
there from `test_analytics.py`). Expected values come from Python 3.14 (the Docker runtime);
3.14 tightened `urlsplit` (IPvFuture must start with a lower-case `v`), so 2 rows are
`py314` and skip on 3.13. `useragent.py` now compiles its patterns with `re.ASCII` (Python's
Unicode `\b` differs from RE2's ASCII `\b`, e.g. `Operaé`); no change for ASCII user agents.
Extra checks run once, not committed: a differential fuzz of the Go ports against Python 3.14
(120k random host / query+referrer / UA / URL cases plus 60k bracket-heavy IPv6 hosts):
0 differences; mutation checks (first-instead-of-last `src`, Go's `unicode.IsSpace`, no `%`
check in IPv6 zones) each turn the vector tests red. Also fixed in nginx: `X-Forwarded-For`
is now `$remote_addr` (was `$proxy_add_x_forwarded_for`, letting clients pick the IP the
per-IP rate limits see); verified with 12 logins carrying 12 different spoofed headers: the
11th is `429`. go test: 43 tests pass (vet, gofmt clean, `-race` clean); pytest 466 passed +
2 skipped on 3.13, 468 passed on 3.14; ruff clean. Compose (`shrtc`): all five services
healthy (redirector via `/redirector -healthcheck`, 18 MB image, nonroot), smoke steps pass
(miss → proxied 302, hit → `X-Served-By: redirector` 302, `POST /<code>` → 405 from the
API, `/healthz` from the API, `/apple` 404 JSON, clicks = 2 in the DB), `docker stop` exits
0 in 0.14 s. Sanity bench only (5 s, CPU shared with other jobs, not a result): 0 errors,
100% of redirects on the fast path, clicks recorded = requests + warm-up exactly.

## M7 D — Auto-attach custom domains to Vercel

No test failures. All 58 new tests passed on their first run, and the full suite stayed green.
The only finding was from ruff: `ISC004` (implicit string concatenation inside a list) in
`test_backfill_attaches_verified_custom_domains`. It was a style issue, not a bug, and
parenthesising the expected line fixed it.

Notes: `app/vercel_domains.py` implements the foundation's `attach` / `detach` hooks against
the Vercel REST API (`GET`/`DELETE /v9/projects/{id}/domains/{name}`,
`POST /v10/projects/{id}/domains`, `POST /v9/…/{name}/verify`), with `?teamId=` when set and
`Authorization: Bearer` built from the SecretStr in a single place. Error mapping: the
ownership TXT challenge isn't met → 422, naming the record(s) from Vercel's `verification`
array; 409 from the add → 409; network errors, timeouts, 5xx, 401/402/403/429, other 4xx and
non-JSON bodies → 502. Neither the detail nor the log carries the token: the detail has only
the status and Vercel's error code, and the log adds Vercel's message. A 400 from the add (a
racing double-click) re-reads the domain instead of matching Vercel's message text. A failed
verify keeps the pending domain on the project, because Vercel's challenge is tied to that
entry. `detach` runs as a background task and never raises. It treats 200/204/404 as done,
refuses the primary host and its aliases, and catches any unexpected exception. Backfill CLI:
`python -m app.vercel_domains --backfill [--dry-run]` attaches every verified custom domain
(`--dry-run` is a read-only GET report), prints one line per domain, never touches
`verified_at` and exits 1 on any failure. Tests mock every call with `httpx.MockTransport`:
switched off, all attach branches, the request shape (header, teamId on/off, quoting), token
secrecy at DEBUG level, detach statuses and exceptions, end to end through `/verify` and
`DELETE /domains` (FakeResolver + scripted Vercel), and the backfill and its dry run. 343
backend tests passing (285 + 58); ruff clean. No frontend change: the domains page already
shows the server's `detail` string on a failed verify.

## M7 integration — merge, smoke test, benchmark (lead)

- No test failures while merging. The only conflicts were in README.md, where A, B and D
  edited adjacent rows of the API and configuration tables. They were resolved by keeping
  each feature's own row. After merging, `./scripts/run_tests.sh` was green for all three
  suites (backend 654 passed / 2 skipped on Python 3.13 (`py314` vectors), frontend 136,
  redirector 43).
- Compose smoke test on the merged stack (manual, with the same steps as CI plus more):
  - the first redirect is a cache miss and is answered by Python; the second is answered by
    the Go fast path (`X-Served-By: redirector`);
  - a password link shows the unlock form, proxied (it is never served by Go): 401 for a
    wrong password, 303 for the right one, and the click is recorded;
  - a one-time link gives a bot preview 200 and spends no use, then 302, then 410, and
    `uses` is 1;
  - the cron endpoint answers 404 without `CRON_SECRET`;
  - 12 logins with spoofed `X-Forwarded-For` values get 429 from the 11th on;
  - the threat loop ran once across 4 workers (Redis lock TTL = the interval) and logged
    that `URLHAUS_AUTH_KEY` isn't set once.
  CI's docker job now also checks the password and one-time steps.
- Benchmark. The sandbox was restarted between the agents' work and the merge and landed on
  a different host, so the 2026-12-07 "before" numbers are no longer comparable: `/healthz`
  alone moved from 1,443 to ~1,800 req/s. Both stacks were therefore measured again, back to
  back, on the same machine (the `dev` worktree at 2c5b453 and this branch).
  - req/s is bounded by the load generator, which shares the 4 CPUs: `/healthz` and the Go
    redirect both reach ~1,700–1,900 req/s.
  - Server CPU per redirect, read from cgroup counters with the new `scripts/bench_cpu.py`,
    shows the real difference: FastAPI took 845–897 µs per redirect, while the redirector
    plus FastAPI take 259–316 µs. The whole stack went from 1,029–1,097 µs to 448–528 µs.
    p50 latency fell from 30–32 ms to 21–23 ms.


## M7 review — independent review findings and fixes (lead)

A fresh reviewer agent read the full diff against `dev`. It reported 10 findings; two
races were reproduced on PostgreSQL 16. Each finding and what was done about it:
1. **Cache refill race (medium).** A redirect that missed the cache could write its
   pre-edit copy back right after a PATCH (new password / limit), a delete or a rescan flag
   had dropped the key, and serve it for the TTL (1 h). Fix: `Cache.add` (set-if-absent,
   Redis `SET NX`) on the miss path. Every change writes the committed state with `set`
   after its commit instead of deleting the key: edit, delete (a tombstone), rescan
   (`_recache`, re-reads the changed rows) and the unlock's stale-entry path. Domain
   deletion keeps the prefix delete; the remaining narrow race there is documented in the
   code.
2. **A rescan flag on the old URL could survive a URL edit (medium).** PATCH loads the row,
   spends up to 10 s in the threat check, then sets `flagged_at = None`. If the column was
   already None when loaded, the ORM leaves it out of the UPDATE. Fix: `flag_modified` on
   both flag columns when the URL changes.
3. **Safe Browsing quota (low-medium).** Bulk scanned before rate limiting, and PATCH
   wasn't rate limited. Fix: bulk validates and charges the limiter first (pass 1), then
   makes one scan for the accepted items only (pass 2). PATCH charges the per-user budget
   when it changes the URL.
4. **Unlock buckets per IPv6 address (low).** Fix: `protect.ip_bucket` (an IPv6 /64, an
   IPv4-mapped address as IPv4). A per-link global cap was not added: it would let one
   attacker lock everyone out of a link. The README says so.
5. **Cubot phones counted as bots (low).** Fix: "cubot" is replaced by a space before the
   bot test, in Python and Go (RE2 has no lookbehind). New shared vectors.
6. **Rollout notes (docs).** Old production ignores passwords, limits and flags, and old
   production edits only drop `l:` keys. Both are now in the README's rollout notes.
7. **`init_db` could stamp a half-migrated dev DB as head (low).** It now decides on the
   `links.uses` column. Migration 0006 skips `threat_urls` if `create_all` already made it.
8. **`reserve_use` trusted a stale cache entry (nit).** Its UPDATE now also requires: not
   flagged, not expired, and no password (GET path).
9. Wrong comment ("4th attempt") fixed.
10. Migration `lock_timeout` lowered from 10 s to 3 s.

Test failures while adding the regression tests (`tests/test_m7_review_fixes.py`):
- `test_{password_added,limit_added,delete}_during_a_cache_miss_*` (6 cases) and
  `test_rescan_flag_during_a_cache_miss_is_not_undone`: `sqlite3.OperationalError:
  database is locked`.
  - Root cause: the test paused the visitor inside `service.resolve_link`, that is, inside
    the miss path's open session. On SQLite the deferred transaction's SELECT holds a
    SHARED lock, so the concurrent PATCH / DELETE / rescan can't get the write lock and
    gives up after the 5 s busy timeout. Postgres readers don't block writers, so this is
    the test, not the app.
  - Fix: pause where the race actually is, after the session has closed and right before
    the miss path's cache fill (wrap `cache.add`).
- `test_url_edit_clears_a_flag_committed_after_the_row_was_loaded`: same `database is
  locked`, for the same reason. The edit session's SELECT kept a SHARED lock while the
  simulated rescan wrote.
  - Fix: end the edit session's read transaction after loading. `expire_on_commit=False`
    keeps the loaded (stale) state, which is exactly what a PATCH works from on Postgres.
- `test_ip_bucket[203.0.113.7-203.0.113.7]`: `AttributeError: 'IPv4Address' object has no
  attribute 'ipv4_mapped'`.
  - Root cause: a real bug in the new `ip_bucket`. Only `IPv6Address` has `ipv4_mapped`.
  - Fix: branch on the version first.
- `test_bulk_keeps_item_order_and_scans_only_accepted_items`: item 2 got 429 instead of
  being created.
  - Root cause: a wrong assumption in the test. `"nope"` passes the schema (it's a
    string), so it is charged to the rate limit and only then rejected by `validate_url`
    with a 422, as before this change.
  - Fix: use a schema-invalid item (`{"url": ""}`).
- `test_unlock_attempts_from_one_ipv6_64_share_a_bucket`: `no such table: domains`.
  - Root cause: `VERCEL=true` (needed so `client_ip` reads `X-Real-IP`) switches
    `AUTO_CREATE_TABLES` off by default.
  - Fix: pass `auto_create_tables=True`.
- `test_unlock_attempts_from_one_ipv6_64_share_a_bucket` (second run): 422 `alias must be
  3-32 chars`.
  - Root cause: the test's alias `v6` is two characters (the same slip as in the foundation
    tests).
  - Fix: alias `ipv6`.
- Full suite after the cache fix, 5 failures: `test_domains.py::test_cache_isolation_and_targeted_invalidation`,
  `test_edit_delete.py::{test_edit_url_applies_to_next_redirect, test_edit_with_redis_cache,
  test_delete_returns_410_even_when_cached}` and
  `test_threats.py::test_rescan_flags_and_unflags_and_invalidates_cache`. Each asserted
  that the cache key is gone (`is None`) after an edit / delete / rescan.
  - Root cause: expected drift. These writers now store the committed state (the new URL, a
    tombstone, the flagged entry) instead of deleting the key; that is the fix for finding 1.
  - Fix: assert the cached entry IS the new state, which is a stronger check than "gone".
    The other host's key staying untouched is still asserted.

## M8: CHECKLIST clean-up

Bug fix 4: stale items in CHECKLIST.md after PR #1 merged into `dev` (`51a7bef`). Checked each
against the code and DEVLOG; no code changed.
- `/apple` check (M7 C): ticked, verified in the compose smoke (`/apple` → 404 JSON from the API).
- `optional_user` (M1a): does not exist; only `current_user` is in `main.py`. Wording corrected.
- "PR into `dev`": ticked, merged as PR #1.
- Email: Google SMTP → Resend, marked (M8). VPS and Caddy stay open.

## M8 foundation — migration 0007, access.py, email, hooks

Spec: `plan.md` section (a). Everything the feature agents need exists, with behaviour of the
existing flows unchanged.

Decisions:
- The account flags are on `MeOut` (`/auth/me`), not `UserOut` (plan A.6 changed). See "Failures".
- `click_flush` is called once, from `clicks.write_batch` (after the commit), not also from
  `write_click`: `write_click` is a batch of one and calls `write_batch`, so a second call
  would count every direct-mode click twice.
- `verification.py` imports `Principal` only under `TYPE_CHECKING` (access.py imports it).
- A blank `LOG_EMAIL_BODIES` (compose `${X:-}`) means off; the compose default is `false`.
- Migration proven on PostgreSQL 16 in a throwaway cluster (0005 → 0006 → 0007 with users
  present: backfill equal to `created_at`, M7-style INSERTs succeed with NULL
  `email_verified_at`, model/migration diff `[]`, downgrade to 0006 and upgrade back).
- nginx: `map` is legal because the file is installed as `conf.d/default.conf`, which nginx
  includes inside `http {}`. `nginx -t` passes on `nginx:1.29-alpine` (the image the web
  Dockerfile uses) and a live run shows a valid client `X-Request-ID` forwarded unchanged
  and an invalid or missing one replaced.

Failures (recorded before fixing):
- `tests/test_migrations.py::test_init_db_stamps_head_for_current_dev_db` failed after the
  `init_db` change with `no such column: email_verified_at` from 0007's backfill.
  - Root cause: expected drift. The test's fake `users` table had only `id`, which is now an
    M7 shape (no sentinel), so `migrate` correctly stamped `0006` and ran 0007 against a
    table that was not real.
  - Fix: give the fake `users` the `email_verified_at` column (what a current M8 create_all
    DB has), and add the M7 case as its own test.
- `tests/test_auth.py::test_register_ok_sets_cookie_and_normalizes_email` failed with the new
  `UserOut` fields (`email_verified`, `totp_enabled`, `is_admin`, `verification_required`).
  - Root cause: the test pins the exact key set of the register response
    (`{"id","email","created_at"}`).
  - Fix: `UserOut` keeps its M7 shape for register and login (backward compatibility). The
    four account flags moved to `MeOut(UserOut)`, returned by `GET /auth/me` (`schemas.me_out`),
    which the SPA already calls on load. test_auth.py is untouched.
- Frontend foundation: `src/App.test.tsx` "sidebar shell" failed after the Settings nav link
  was added.
  - Root cause: the test pins the nav to exactly Links, Bulk and Domains (labels and hrefs).
  - Fix: the expected lists now include Settings. The Admin link is covered separately in
    `src/M8Routes.test.tsx`: it shows only for admins.

## M8 A — account security

### Failure 1: `test_concurrent_submissions_of_one_code_succeed_once`

- Error: `sqlite3.OperationalError: database is locked` on the replay-guard
  `UPDATE users SET totp_last_step=? ... WHERE totp_last_step IS NULL OR totp_last_step < ?`.
- Root cause: a test bug, not a production bug. Each concurrent attempt first did
  `s.get(User, 1)` and then the UPDATE in the SAME SQLite transaction. SQLite refuses to
  upgrade a read transaction to a write one while another writer is active (it answers
  SQLITE_BUSY immediately to avoid a deadlock). Production code runs the UPDATE as the first
  statement of its transaction, and Postgres row locks would simply serialise the writers.
- Fix: load the user once, outside the race, and give every attempt a fresh session whose first
  statement is the guarded UPDATE.

### Failure 2 (merge, lead): 4 tests in `SecuritySection.test.tsx` after merging A onto B

- Tests: change password → "checks the new password locally", "shows a wrong current password
  without logging out"; two-factor → "keeps 2FA off and shows the error on a wrong code", "shows
  a wrong password or code on disable". Each passed on A's branch alone.
- Error: `Found multiple elements with the role "alert"`, plus `unmocked request: GET /api/v1/keys`.
- Root cause: an interaction between the two branches, not a bug in either. A's tests render the
  whole `/app/settings` page; after the merge that page also mounts B's `ApiKeysSection`, which
  loads `GET /api/v1/keys`. The tests did not mock that call, so the keys section showed its own
  error alert next to the one the test was checking.
- Fix: `mockApi` answers `GET /api/v1/keys` with an empty list by default (like the existing
  `/auth/me` default), so any test that renders the Settings page gets a quiet keys section.
  Tests that care about keys still override it.

### Notes (no failures)

- `ensure_verified` has one fixed message ("verify your email address to create links, domains
  or API keys") instead of one per call site: its signature carries no action and `access.py`
  (not owned by A) calls it.
- `UserOut` keeps its M7 shape; the SPA reads the account flags from `/me` after login, register
  and the MFA step (`auth.tsx`). `useAuth.ts` (the context type) changed with it: `login` now
  resolves to `null` when a second step is needed, and `refresh` / `loginMfa` were added.
- The forgot-password background task catches and logs its own failures instead of reusing
  `email.send_in_background`: it needs a database session and the send in one task.

## M8 B

### Failure 1: first Bearer request crashed with `TypeError: can't compare offset-naive and offset-aware datetimes`

- **Symptom:** every Bearer request that wrote `last_used_at` raised inside `require_link_scope`
  (11 backend tests failed).
- **Root cause:** `session.execute(update(ApiKey).where(... last_used_at <= cutoff))` is an
  ORM-enabled UPDATE, whose default `synchronize_session="auto"` first tries to evaluate the
  WHERE clause in Python against the `ApiKey` already loaded in the session. SQLite returns
  that row's datetimes naive, while `cutoff` is aware, so the Python-side comparison blows up.
  The SQL itself was fine.
- **Fix:** `.execution_options(synchronize_session=False)`. The in-memory object is not read
  again after the write, and the database performs the comparison (that is the point of the
  conditional UPDATE).

### Failure 2 (test bug): second user could not create the shared fixture link

- **Symptom:** `409 alias already taken` in `setup()` of `test_bearer_auth.py` when two users
  were created in one test.
- **Root cause:** the helper gave every user the same alias `abc1234`; aliases are globally unique.
- **Fix:** the helper takes the alias per user; the second user's link gets another code.
  (Follow-on: `test_key_only_sees_its_owners_links` then expected 0 links for a user who now
  has one; it asserts the list is exactly that user's own link instead.)

### Failure 3 (merge, lead): `test_unverified_owner_cannot_create_links_with_a_key` after merging A

- **Symptom:** `assert 403 == 201` on `POST /api/v1/keys`, the step that creates the key the
  test then uses. Passed on B's branch alone.
- **Root cause:** a stale assumption in the test, not a product bug. B wrote it while
  `verification.ensure_verified` was still the foundation's no-op, and monkeypatched in a fake
  policy for the link step only. A made the policy real, and key creation is itself a
  `verified=True` route, so under `strict_client` an unverified user is now refused one step
  earlier (correctly: "verify your email address to create links, domains or API keys").
- **Fix:** the test uses A's real policy instead of the fake: verify the owner, create the key,
  then clear `email_verified_at` and check the key is refused on `POST /links` with 403. That
  still proves the point of the test: `verified=True` routes check the key's OWNER.

## M8 C

Both failures were found by the first `go test ./...` run of `cli/` and recorded here before fixing.

### Failure 1: `auth login` with a rejected key lost the "key not saved" context

- **Symptom:** `TestLoginDoesNotSaveAKeyTheServerRejects` expected `key not saved` in stderr, got
  only `error: invalid or expired API key (HTTP 401)`.
- **Root cause:** `login` wraps the API error (`fmt.Errorf("key not saved: %w", err)`), but
  `fail()` used `errors.As` to dig out the `*APIError` and printed its `Detail`, throwing away
  every wrapper's text. Any context added by a caller would have been dropped the same way.
- **Fix:** `APIError.Error()` now returns just the detail, and `fail()` prints `err.Error()`
  (masked); the status and Retry-After still come from `errors.As` for the `(HTTP n)` suffix
  and the JSON fields.

### Failure 2 (test bug): bulk chunking test saw empty request bodies

- **Symptom:** `TestBulkChunksAtServerLimit`: exit 6, "250 row(s) failed", although the fake
  server answered `ok` for every item it was sent.
- **Root cause:** the test harness records each request with `io.ReadAll(r.Body)` before
  calling the test's handler, so a handler that decodes the body (to answer once per item)
  read an empty stream and returned zero results. Product code was fine.
- **Fix:** the harness puts the bytes back (`r.Body = io.NopCloser(bytes.NewReader(body))`)
  after recording them.

## M8 D

Public abuse reports and admin moderation. Logic lives in `moderation.py`; `routes_reports.py`
and `routes_admin.py` are thin. Choices worth remembering:
- `unlock_page` gained an optional `report_url` argument and its four call sites pass
  `moderation.report_page_url(...)`, because the page has no settings or request of its own.
- The 403 page and the unlock page use `BASE_URL` for the report link (the SPA is hidden on custom hosts).
- `submit_report` closes its read transaction before the INSERT (see the SQLite failure below).
- `test_threats.test_flagged_redirect_serves_inert_disabled_page` was adjusted for the new anchor.

### Failure: `test_flagged_redirect_serves_inert_disabled_page` (test_threats.py)
- **Root cause:** the test asserted `"href" not in body` to prove the 403 page offers no way
  to the target. M8 D adds a "Report this link" anchor to that page (and to the unlock page),
  so the page legitimately contains one `href`. The invariant the assertion protects ("no link
  to the destination") is unchanged.
- **Fix:** the test now asserts the only `href` is the report page on BASE_URL and that the
  destination text still never appears.

### Failure: `test_concurrent_duplicate_reports_store_one_row_and_both_get_202`
- **Symptom:** `sqlite3.OperationalError: database is locked` from the report INSERT when
  five identical reports arrive at once (SQLite only; PostgreSQL gives the unique violation
  the code expects).
- **Root cause:** `fix_sqlite_transactions` makes every session transaction an explicit
  deferred `BEGIN`. `submit_report` first ran two SELECTs (host check, link lookup), which
  took a SHARED lock, and then INSERTed. Two connections each holding SHARED and both trying
  to upgrade to RESERVED is a deadlock, so SQLite returns SQLITE_BUSY immediately and the
  busy timeout never applies. The dedupe constraint was never reached.
- **Fix:** end the read-only transaction (`await s.rollback()`) after the lookups and before
  the INSERT, so the write starts a fresh transaction that simply queues behind the other
  writer; the loser then hits `uq_reports_dedupe`, is caught as `IntegrityError` and still
  gets 202. Holding no read lock across a write is good practice on PostgreSQL too.

### Failures while writing the D tests (test-side, no app bug)
- `disable ... idempotent`: the first disable response serialised `disabled_at` as aware
  (`...Z`), the second as the naive value SQLite returns. Root cause: the route returned the
  raw attribute. Fix: both responses go through `models.as_utc`.
- `disable ... redis cache`: the test grepped the raw JSON for `"f":0`; the cache writes
  `false`/`true`. Root cause: wrong assumption in the test. Fix: parse the JSON.
- Password-link tests got 404: alias `pw` is below the 3-character minimum, so the link was
  never created. Fix: alias `pwl`.

### Failure (merge, lead): 22 tests in `test_admin_moderation.py` after merging A and D

- **Symptom:** every test using the `world` fixture failed in setup with
  `403 "verify your email address to create links, domains or API keys"` on the owner's
  `POST /api/v1/links`. Passed on D's branch alone.
- **Root cause:** D was built on the foundation, where `ensure_verified` was a no-op. The fixture
  passes a `RecordingSender`, so email counts as configured, and with `REQUIRE_VERIFIED_EMAIL`
  unset A's real policy now requires a verified email before creating a link. The fixture's
  users never verify. A test-setup mismatch, not a product bug: the gate is doing its job.
- **Fix:** the `world` fixture and the four tests that build their own app pass
  `require_verified_email=False` to `make_settings`. These tests are about moderation,
  and the verification gate has its own tests in `test_email_verification.py`.

## M8 E

- `test_request_id.py::test_access_log_line_has_the_same_id` failed with `IndexError`: no
  `shrt.access` record was captured.
  - Root cause: the test asked for the line of `/healthz`, which is logged at DEBUG on purpose
    (probes would drown the log), and `caplog.set_level(DEBUG)` lowers only the root logger.
    The `shrt` logger keeps the app's `LOG_LEVEL` (INFO), so the DEBUG record never exists.
    A test bug, not an app bug.
  - Fix: the test requests an ordinary route (`/api/v1/auth/me`). The quiet-route behaviour
    gets its own test in `test_logging.py`.
- `test_logging.py::test_no_secret_reaches_the_logs[link_with_password_unlock_and_redirect]`
  failed: the destination URL (`...?access=dest-secret-query-value`) was in the captured logs.
  - Root cause: the test called `caplog.set_level(logging.DEBUG)` on the ROOT logger, which
    also switches on `aiosqlite`'s DEBUG records. Those print every SQL statement with its
    bound parameters, including the INSERT of the link's URL. Not app code: in production the
    root logger stays at WARNING (`configure_logging` raises only the `shrt` and `app`
    loggers), so these records are never emitted. The test, not the app, enabled them.
  - Fix: the test lowers only `shrt` and `app` to DEBUG (every line the app itself can write).
    `test_configure_logging_is_idempotent_and_sets_our_levels_only` pins that third-party
    loggers keep the root's level. README notes that a deployment must not set the root (or
    `sqlalchemy.engine`) to DEBUG on production data.
- Full suite, two older tests failed once the hooks became real (both are tests of the
  foundation stubs / of CLI output, outside E's own files):
  - `test_m8_foundation.py::test_observability_stubs_are_harmless_no_ops` asserted
    `observe_limiter(limiter, "links") is limiter`, true only while the hook was a stub.
    Root cause: the hook now returns a counting wrapper. Fix: the test asserts the wrapper
    delegates (`allow` and `limit`) instead of being the same object.
  - `test_vercel_domains.py::test_backfill_dry_run_output` compares the whole of stdout with
    the CLI's two report lines, and got JSON log lines too. Root cause: `create_app` (run by
    the first half of the test) installs the JSON handler on the root logger, on stdout, and
    it stays installed for the rest of the process. The real CLI is its own process, never
    builds an app and so has no such handler, so this is test cross-talk, not a product bug.
    (Logs stay on stdout on purpose: Vercel shows stderr lines as errors.) Fix: the test calls
    `logs.reset_logging()` after leaving the client, before running the CLI function.

Verification notes and decisions:
- Multiprocess: `docker compose build api` fails in the agent sandbox (`uv sync` cannot reach
  PyPI through the proxy), so the stack was not run. Instead a real `uvicorn app.main:app
  --workers 4` ran with `PROMETHEUS_MULTIPROC_DIR` set and a token: 40 unknown-code requests
  and 10 `/api/v1/auth/me` requests (spread over the workers) gave exactly 40 / 10 in one
  `/metrics` response, with 4 counter and 4 histogram files in the directory. The Dockerfile
  `CMD` is covered by a text test (clean the directory, then `init_db`, then uvicorn).
- Logs go to stdout, not stderr: Vercel shows stderr lines as errors, and a CLI that prints a
  report on stdout is only affected inside a test process (see above).
- uvicorn's own traceback for an unhandled exception ("Exception in ASGI application") is
  still written by uvicorn after our catch-all handler answered, with its plain format and
  without redaction; our JSON line (with the request ID) is the one to use. Not changed:
  silencing it would hide errors outside request handling.
- Tests had to use `ASGITransport(raise_app_exceptions=False)` to observe the 500 response:
  Starlette re-raises after the catch-all handler has answered, which is what makes uvicorn
  log the traceback.

## M8 bug fixes (BF1-BF3)

- **BF1** Flaky backend test from 2026-12-02: environment leak, not timing. Tests that build `Settings(...)` directly also read the shell's variables and `.env`; a shell left over from the Vercel verification (`DATABASE_URL_UNPOOLED`, `VERCEL_URL`, `VERCEL=1`) broke them. Fix: autouse `_hermetic_settings_env` fixture in `tests/conftest.py`, regression test `tests/test_hermetic_env.py`, `-rf` in `scripts/run_tests.sh`. Details in the 2026-12-02 entry.
- **BF2** `MemoryRateLimiter` never deleted keys (`defaultdict`, and even a rejected call created one), so every IP/email stayed forever. Fix: delete emptied keys, `.get` instead of indexing, sweep every 1024 calls, LRU cap `max_keys`.
- **BF3** `RedisRateLimiter` used a fixed window (`INCR` per `time // window`), so `limit` hits at the end of one window plus `limit` at the start of the next passed (about 2x in one window-length span). Fix: Lua sorted-set sliding window on Redis `TIME`, new prefix `rl2:` so M7 code (still in production) never shares counters. `lupa` works with fakeredis, so no two-bucket fallback.
- Test failure 1: the new 200k-key flood test hung (suite looked stuck).
  - Root cause: on every new key at the cap I ran a full `_sweep`; with all keys still live that is O(max_keys) per call, so the flood was quadratic (and a real attacker could burn CPU the same way).
  - Fix: at the cap only evict the LRU key (O(1)); the full sweep stays amortised on the call counter.
- Test failure 2: `test_redis.py::test_app_with_redis` asserted `rl:login:email:...:*` exists.
  - Root cause: expected drift, the key is now the sorted set `rl2:login:email:<email>`.
  - Fix: assert that key exists.

## M8 bug hunt

- **Bug 1: ADMIN_EMAILS promotes an unverified registrant** (`tests/test_m8_bughunt.py::test_unverified_admin_email_is_not_promoted`, failed before the fix).
  - Symptom: whoever registers an address listed in `ADMIN_EMAILS` first gets `is_admin=True` at once, without ever proving they own the mailbox. They can enrol their own 2FA and the real owner is locked out of the moderation queue (a password reset does not bypass 2FA).
  - Root cause: `service.sync_admin_flag` and `sync_admins_at_startup` compared only the address string, never `email_verified_at`.
  - Fix: when `ctx.verification_required` is on, an address counts as admin only once its `email_verified_at` is set (the next login or startup promotes it). Without a mail sender nothing can be verified, so behaviour there is unchanged.

- **Bug 2: duplicate `X-Request-ID` on proxied responses** (`redirector/requestid_proxy_test.go::TestProxiedResponseCarriesOneRequestIDHeader`, failed before the fix).
  - Symptom: a request the Go redirector proxies to Python came back with `X-Request-ID` twice (`id, id`). The existing tests used `Header().Get`, which only sees the first value, and their fake API never echoed the header.
  - Root cause: `ServeHTTP` sets the header on the response, then `httputil.ReverseProxy` copies the API's response headers with `Add`, and Python echoes the same ID.
  - Fix: a `ModifyResponse` on the proxy drops the API's copy (the value is identical by construction).

- **Bug 3: a non-ASCII "code" makes the 2FA endpoints answer 500** (`tests/test_m8_bughunt.py::test_non_ascii_digits_are_not_a_totp_code`, failed before the fix).
  - Symptom: sending six Arabic-Indic digits as the code to `/login/mfa`, `/2fa/enable` or `/2fa/disable` raised `TypeError: comparing strings with non-ASCII characters is not supported` (a 500 and an ERROR log line, instead of 401/400/403).
  - Root cause: `_TOTP_RE = r"\d{6}"` on a `str` matches every Unicode decimal digit, and `hmac.compare_digest` refuses a non-ASCII `str`.
  - Fix: `[0-9]{6}`. Such input now fails the shape check (and, in `check_second_factor`, is treated as a recovery-code attempt, which simply does not match).

- **Bug 4: a password change leaves outstanding reset links alive** (`tests/test_m8_bughunt.py::test_change_password_kills_outstanding_reset_links`, failed before the fix: the old link still reset the password, 204).
  - Symptom: user requests a reset, then changes the password (typically because they suspect the mailbox or account is compromised); the earlier reset email still works for up to an hour.
  - Root cause: only `reset_password` called `tokens.retire_all(..., RESET)`; `change_password` stamped `password_changed_at` and nothing else.
  - Fix: `change_password` retires the user's unused reset tokens in the same commit as the new hash.

- **Bug 5: the CLI sends the API key over plain http without a word** (`cli/cleartext_test.go`, no warning before the fix).
  - Symptom: `SHRT_BASE_URL=http://sho.example.com shrt list` (or a typo'd `--base-url`) sent `Authorization: Bearer shrt_...` in the clear, silently.
  - Root cause: `normalizeBase` only checks that the scheme is http or https.
  - Fix: `newClient` prints a one-line stderr warning when the base URL is `http://` and the host is not loopback (localhost, 127.0.0.0/8, ::1). Not an error: a deliberate internal http deployment still works; stdout/JSON are untouched.

## M8 review fixes

Findings of the independent review of M8. One commit per finding; tests are in
`backend/tests/test_m8_review_fixes.py` unless noted.

- **F2 + F11: admin rights came from a stored column that every cold start rewrote** (`test_removed_admin_is_refused_on_the_very_next_request`, `test_startup_with_other_admin_emails_changes_no_users_rows`, `test_unverified_listed_address_is_not_admin_when_verification_required`, `test_stored_is_admin_column_grants_nothing`; all failed before the fix).
  - Symptom: (F2) Preview and production share one database but can have different `ADMIN_EMAILS`; a preview cold start ran `sync_admins_at_startup` and demoted or promoted PRODUCTION admins. (F11) `require_admin` read `users.is_admin`, so an admin removed from `ADMIN_EMAILS` kept access until their next login or a cold start.
  - Root cause: the env var was copied into a shared column and the column was trusted for authorization.
  - Fix: one helper `admins.is_admin(ctx, user)` decides from the CURRENT settings (email in `admin_emails`, case-insensitive; plus `email_verified_at` when verification is required, keeping f837612). `require_admin` and `/auth/me` use it. The lifespan sync and the login/register sync are removed; the column stays (additive-only migrations) but is never written or read for a decision.
  - Existing tests that assumed the sync were updated, keeping their intent: `test_sync_admins_at_startup_is_authoritative_both_ways` (now asserts no write), `test_m8_bughunt::test_unverified_admin_email_is_not_promoted` (reads `/auth/me`), `test_logging` flow (admin via `ADMIN_EMAILS`).

- **F4: per-key rate buckets multiplied a user's budget** (`test_two_keys_together_cannot_exceed_the_user_limit`, failed before the fix: alternating two keys got 6 of 6 creates through a limit of 4).
  - Root cause: `Principal.rate_key` gave each API key its own `key:<id>` bucket and nothing charged the owner's `user:<id>` bucket, so N keys (up to 25) meant N times the create budget and N times the Safe Browsing quota spend.
  - Fix: a Bearer call must pass BOTH the key's bucket and the owner's bucket (`Principal.rate_keys`, `ratelimit.allow_all`); the key is checked first so a runaway key is throttled without charging the owner. Same 429 messages and `Retry-After`.
  - Test failures caused by the intended change: `test_user_budget_and_key_budget_are_separate` and `test_two_keys_of_one_user_have_separate_budgets` in `test_bearer_auth.py` asserted the old behaviour (a key keeps working once the user bucket is spent). Root cause: the old design is the bug. Fix: replaced by `test_key_calls_spend_the_owners_budget_too` (the second case is covered by `test_two_keys_together_cannot_exceed_the_user_limit`). Accepted trade-off: a key now shares the owner's bucket, so a runaway key can use up the browser session's budget too.
  - Also updated: `test_m8_foundation.py::test_principal_rate_key_and_via_key` (now `..._rate_keys_...`), which asserted the single `rate_key` property that no longer exists.

- **F5: SQL parameters could reach the logs** (`test_db_errors_do_not_carry_bound_parameters`, `test_log_scrubber_strips_a_parameters_section`; both failed before the fix).
  - Root cause: an unexpected SQLAlchemy error message ends in `[parameters: (...)]` with the bound values (emails, password and token hashes, reporter emails), and the catch-all handler logs it with `exc_info`.
  - Fix: `hide_parameters=True` on the engine (`db.make_engine`); and, as defence in depth, `logs.scrub_text` drops any `[parameters: ...]` section.

- **F8: a login in flight survived a concurrent password reset** (`test_login_in_flight_does_not_survive_a_password_reset`, `test_mfa_step_is_not_issued_after_a_password_reset`; both failed before the fix: 200 and a cookie).
  - Root cause: `login` loaded the user, verified the OLD password (Argon2, slow), then issued a cookie with `iat=now`, which is at or after `password_changed_at`, so a reset that landed during the verify did not invalidate it. The MFA cookie had the same gap.
  - Fix: after a successful verify, re-read `password_hash` with a fresh column query (not the identity-mapped row); if it differs from the hash that was verified, answer exactly like a wrong password (401, same message), before any cookie is set.

- **F9: a stale owner PATCH could un-disable a link in the cache** (`test_stale_owner_edit_does_not_undisable_the_cache_entry`, failed before the fix: `f=False` in the entry).
  - Root cause: `edit` loaded the link, then (after threat checks and a possible Argon2 hash) committed and called `cache_link(link)` with the row it loaded earlier. An admin's disable in between is not in that object (the UPDATE only writes the changed columns), so the `l2:` entry was rewritten with `f=0` over the admin's `f=1`.
  - Fix: `edit` refreshes the row after the commit and builds the cache entry (and the response) from it. The `l2:` JSON shape is unchanged.

- **NUL bytes in free text** (`test_nul_in_a_public_report_is_a_422_not_a_500`, `test_nul_in_admin_and_key_text_is_a_422`; failed before the fix, on SQLite they were accepted).
  - Root cause: Postgres text columns reject `\x00` (asyncpg raises, so a 500 on production), while SQLite stores it, so the tests never noticed. Affected inputs: the public report's `short_url`, `details` and `reporter_email`, the admin disable `reason`, the dismiss `host`/`code` (bound into a WHERE) and the API key `name`.
  - Fix: one shared `schemas.NoNul` type (an `AfterValidator`), a 422 like every other schema error. Not covered by an automated Postgres test (the suite runs on SQLite); the test pins the schema-level rejection instead.

- **F10: single-use tokens stayed in the browser URL** (vitest in `AccountPages.test.tsx`: `removes the token from the address bar once it has been read` for verify-email and `removes the token from the address bar but still sends it` for reset-password; both failed before the fix).
  - Root cause: both pages read `?token=` with `useSearchParams` on every render and never cleaned the address bar, so the token sat in history and could leak through `Referer` on later navigations.
  - Fix: a shared `useUrlToken` hook captures the token once into state, then replaces the URL without it (`setSearchParams(..., {replace: true})`). The API still receives the captured token.

## Resend retry

- **15 new retry tests failed on the first run** (`test_email_retry.py`, plus `test_resend_sender_raises_on_http_error`: every case that ends in a final failure raised `RuntimeError: No active exception to reraise`).
  - Root cause: `ResendSender.send` decided whether to retry after the `except` blocks had ended, then used a bare `raise`, which only works inside a handler (ruff PLE0704 flagged it too).
  - Fix: the handlers store the exception in `error`, and `send` raises that after the decision.

## Reserved alias metrics in the Bulk preview

- **The Bulk CSV preview marked alias `metrics` as OK, then the server rejected the row** (vitest: `bulk.test.ts` `flags metrics (nginx has an exact /metrics location), in any case`, `matches the backend's reserved aliases (testdata/reserved_aliases.json)` and `Bulk.test.tsx` `flags the reserved alias metrics in the preview and does not send that row`; all failed before the fix).
  - Symptom: a row with alias `metrics` (any case) showed `OK` in the preview and was counted in "Create N links"; the API then answered that row with 422 `alias is reserved`. The unit test got no error for the alias, the sync test could not read the list (`RESERVED_ALIASES is not iterable`, it was not exported) and the page test saw `1https://a.examplemetricsOK`.
  - Root cause: M8 added `metrics` to `schemas.RESERVED` (nginx has an exact `/metrics` location) but the copy in `frontend/src/bulk.ts` ("same list as the backend") was not updated, and nothing compared the two.
  - Fix: `metrics` added; the list is now the exported, sorted `RESERVED_ALIASES`. New shared `testdata/reserved_aliases.json` is the sync guard: vitest (`bulk.test.ts`) checks `RESERVED_ALIASES` against it and pytest (`backend/tests/test_shared_vectors.py`) checks `schemas.RESERVED`, so changing either list alone fails one suite.

## Security and robustness fixes (bug list, 2026-12-15)

- **Bug 5b: the redirector's Redis click-event list was unbounded** (`TestClickEventsListIsCapped`, `TestLoadConfigClickEventsMax`, `TestClickEventsUnderTheCapDropNothing`; failed before the fix: the redirector tests did not compile, `f.srv.clickEventsMax undefined (type *redirector has no field or method clickEventsMax)`).
  - Root cause: `recordClick` RPUSHed every click to `clicks:events:id` and nothing bounded it. The Python flusher is the only consumer, so if it stops, or the API runs `CLICK_MODE=direct`, the list (and Redis memory) grows forever.
  - Fix: new `CLICK_EVENTS_MAX` (default 100000, a positive integer, same as the Python `click_events_max`). In the same MULTI the redirector now does `RPUSH` then `LTRIM -max -1` (keeps the newest); `HINCRBY` is unchanged, so `links.clicks` totals stay exact and only analytics rows are dropped. Events over the cap (RPUSH length minus max) are added to an atomic `droppedClicks` counter and logged as a throttled warning (`click events dropped: buffer full`, with `dropped`, `max`, `total_dropped`, `request_id`). Event JSON, keys and error handling are unchanged.
- **Bug 4: sessions could not be revoked** (`test_fix_revoke_sessions.py`: `test_revoke_all_logs_out_other_sessions_but_keeps_this_one`, `test_revoke_all_needs_a_cookie_session_and_csrf`, `test_enabling_2fa_logs_out_other_sessions_but_not_this_one`, `test_a_pending_mfa_login_from_before_a_revoke_cannot_finish`; failed before the fix: `assert (404 == 204)` and `assert 404 == 401` for the missing route, and the 2FA enable response carried no new cookie).
  - Root cause: a session was valid until its JWT expired (`session_days`). The only revocation was `password_changed_at`, so a stolen or forgotten cookie could not be killed without changing the password; logout only clears the browser's own cookie, and enabling 2FA left every earlier session (including an attacker's) logged in.
  - Fix: new nullable `users.sessions_valid_after` (migration 0008, additive). `access.session_principal` and the MFA step two reject a cookie whose `iat` is below the floor of `max(password_changed_at, sessions_valid_after)` (same second-floor rule). New cookie-only `POST /api/v1/auth/sessions/revoke-all` (CSRF enforced, API keys get 401, per-user rate-limit bucket) stamps it, re-issues this device's cookie and answers 204. Enabling 2FA stamps it in the same guarded UPDATE and re-issues the cookie. Settings > Security gets a "Log out everywhere" button.
- **Bug 3: deceptive and local/private target URLs were accepted** (pytest: `test_fix_target_urls.py` `test_create_rejects`, `test_bulk_rejects_per_row_and_still_creates_the_rest`, `test_patch_rejects_and_leaves_link_unchanged`, and `test_shared_vectors.py::test_target_url` for the userinfo and local/private vectors; vitest: `bulk.test.ts` `target URLs (testdata/target_url_vectors.json)`; all failed before the fix: 201 instead of 422, vitest could not import `validateUrl`).
  - Root cause: `service.validate_url` only checked scheme, host presence and own hosts. `https://paypal.com@evil.example` (the visible "host" is userinfo, the real host is `evil.example`), `localhost`, loopback/private/link-local IPs (also as `2130706433`, `0x7f.1`, `0177.0.0.1`, `127.1`, `[::ffff:127.0.0.1]`) all passed, for create, bulk and PATCH alike.
  - Fix: `validate_url` now rejects any userinfo, or an `@` or `\` in the netloc (browsers read `\` as `/`), with 422 `url must not contain a username or password`; and `localhost`, `*.localhost` or an IP that is loopback, private, link-local or unspecified with 422 `url must not point to a local or private address`. IPv4 hosts are parsed the WHATWG way browsers do (`parse_ipv4_whatwg`), IPv4-mapped IPv6 is unwrapped, classification uses `ipaddress`, and there are no DNS lookups. The Bulk preview (`bulk.ts` `validateUrl`, now exported) applies the same rules and messages; `testdata/target_url_vectors.json` is run against both sides. One existing test used a userinfo spelling as a URLhaus spelling variant (`test_threats.py`): changed to a trailing-dot spelling.
- **Bug 1: several instances without Redis served stale redirect-cache entries for an hour** (`test_other_instance_stops_serving_a_stale_plain_entry`, `test_vercel_without_redis_also_uses_the_short_ttl`, `test_workers_without_redis_uses_the_short_ttl_and_warns_once` and the settings tests; failed before the fix: `assert 302 == 200` (instance B still redirected past a password added on instance A), `assert 3600 == 5`, `Settings` has no `workers`).
  - Root cause: without `REDIS_URL`, `create_app` always built `MemoryCache(..., CACHE_TTL_SECONDS)` (3600 s). With several Vercel instances or `uvicorn --workers $WORKERS` an edit or delete updates only the instance that handled it; the others kept the old entry for up to an hour (a deleted link kept redirecting, a password added to a plain link was bypassed). The memory rate limiters are per instance for the same reason.
  - Fix: new settings `WORKERS` (default 1, the variable Docker already uses) and `MEMORY_CACHE_TTL_MULTI_SECONDS` (default 5). With no Redis and (`VERCEL` or `WORKERS > 1`) the in-process cache uses the short TTL and one startup WARNING says so (and that rate limits are per instance). Single-process dev, tests and any Redis deployment are unchanged.

- **Bug 2: a link password could be brute-forced from many addresses** (`test_many_ips_share_one_per_link_budget`, `test_correct_password_is_refused_while_the_link_bucket_is_spent`, `test_the_link_limit_is_configurable`; failed before the fix: `assert 401 == 429` for the 31st wrong guess from a fresh IP, `assert 303 == 429` for the right password).
  - Root cause: `protect.unlock` charged only `unlock:{ip bucket}:{link_id}` on the auth limiter. Link passwords can be 4 characters and each client address has its own budget, so many addresses together could guess one link's password without ever being limited.
  - Fix: new setting `UNLOCK_LINK_RATE_LIMIT_PER_MINUTE` (default 30) and a separate `unlock_limiter` (Redis or memory, 60 s window, metrics label `unlock`) on `AppContext`. `unlock` now charges BOTH the per-client key and `unlock:link:{link_id}` before verifying (no short-circuit); if either refuses it returns the same 429 page, with Retry-After from the refusing limiter's window. Trade-off, pinned by a test: while the link bucket is spent even the correct password gets 429 for the rest of the minute.

- **Bug 5b (Python side): the Redis click-event list had no bound** (`test_list_keeps_the_newest_events_and_counters_stay_exact`, `test_bots_are_stored_but_not_counted_and_cap_still_applies`, `test_warning_is_throttled_to_one_per_minute`, `test_default_max_is_100_000_and_comes_from_settings`, `test_create_app_passes_the_setting_to_the_redis_buffer`; failed before the fix: `TypeError: RedisClickBuffer.__init__() takes 2 positional arguments but 3 were given`, `Settings` has no `click_events_max`).
  - Root cause: `RedisClickBuffer.record` RPUSHed every event to `clicks:events:id` and nothing trimmed it. If the flusher stops, or `CLICK_MODE=direct` is set while the Go redirector still pushes, the list grows until Redis runs out of memory.
  - Fix: new setting `CLICK_EVENTS_MAX` (default 100000), passed to `RedisClickBuffer`. In the same MULTI as the RPUSH, `LTRIM -max -1` keeps the newest events; the HINCRBY on the pending hash is unchanged, so `links.clicks` totals stay exact and only analytics rows are dropped. Drops are counted on the buffer (`dropped_total`; no Prometheus counter, `metrics.py` is outside this change) and logged as one WARNING per process per 60 s with the number dropped since the last one.

- **Bug 4 follow-up: 2FA tests used the pre-enable session cookie** (`test_totp.py::test_disable_can_use_a_recovery_code`: `assert 401 == 204` on `POST /api/v1/auth/2fa/disable`; flaky after bug 4: it fails only when register and `2fa/enable` fall in different wall-clock seconds).
  - Root cause: bug 4 makes `2fa/enable` stamp `users.sessions_valid_after = now` and re-issue the caller's cookie; `session_principal` rejects any cookie whose `iat` (second resolution) is below the floor. The `enrol()` helper returned the cookie from registration and the tests kept sending it, ignoring the fresh one in the enable response, so the old token was revoked by design whenever the second ticked over. `test_setup_again_replaces_a_pending_secret_but_not_an_enabled_one` had the same stale-token use (its 409 checks could be 401). App behaviour is intended; the tests were stale.
  - Fix: tests only. `enrol()` now returns `session_token(enable_response)`, and the setup-again test switches to the re-issued cookie after enabling. Reproduced deterministically by patching `time.time` so enable runs 2 s after registration (fails before, passes after).
- **Validation of the new limits** (`tests/test_fix_settings_limits.py::test_non_positive_values_are_rejected`, 8 cases; failed before the fix: `DID NOT RAISE ValidationError` for 0 and -1 on `click_events_max`, `memory_cache_ttl_multi_seconds`, `unlock_link_rate_limit_per_minute` and `workers`).
  - Root cause: the settings added by bugs 1, 2 and 5b were plain ints. `CLICK_EVENTS_MAX=0` makes `LTRIM -0 -1` keep everything while `dropped = len - 0` logs a bogus warning on every click; negatives misbehave too (the Go redirector already rejects <= 0).
  - Fix: `Field(gt=0)` on the three limits and `Field(ge=1)` on `workers`; a bad value now fails at Settings construction. Defaults are unchanged.
- **Bug 3 follow-up: ignorable Unicode in the host hid localhost and 127.0.0.1** (pytest `test_shared_vectors.py::test_target_url` and `test_fix_target_urls.py` for `http://127.0.0.1<U+00AD>/`, `http://local<U+00AD>host/`, zero-width space/joiner, word joiner, variation selector, Mongolian selector, BOM, `LOCALHOST<U+00AD>.`; 11 failed before the fix with 201; vitest failed for the ZWNJ/ZWJ ones).
  - Root cause: `validate_url` only NFKC-normalised the host. Browsers apply UTS46, which first deletes the code points mapped to nothing, so these hosts resolve to loopback while our check saw an ordinary name.
  - Fix: delete `stringprep.in_table_b1` code points (after percent-decoding), then NFKC + casefold, then the existing local checks. `bulk.ts` drops ZWNJ/ZWJ from the authority first (Node's URL throws on those; it already maps the rest). Legit IDN hosts (`bücher.example`) stay allowed (new vectors).

- **Bug 3 follow-up: IPv4-embedding IPv6 forms and two diverging private-range tables** (pytest `test_shared_vectors.py::test_target_url` and `test_fix_target_urls.py` for `http://[::127.0.0.1]`, `[::192.168.0.1]`, `[::2]`, `[64:ff9b::7f00:1]`, `[64:ff9b::a00:1]`, `[64:ff9b::1]`, `[::ffff:0:7f00:1]`; 8 failed before the fix with 201; the `192.0.0.8` vector exposed that TS and Python disagreed, though the Python side happened to pass on 3.13).
  - Root cause: only `::ffff:a.b.c.d` (IPv4-mapped) was unwrapped; IPv4-compatible `::/96`, NAT64 `64:ff9b::/96` and SIIT `::ffff:0:0:0/96` forms reach the same IPv4 host through gateways but were classified as ordinary IPv6. Python used `ipaddress.is_private` (whose list changes between minor versions) while `bulk.ts` had a hand-copied subset of the 3.13 list (no `192.0.0.0/24` beyond two sub-ranges).
  - Fix: one explicit list of refused networks (`LOCAL_V4`, `LOCAL_V6`, `EMBEDS_V4`) written identically in `service.py` and `bulk.ts`, with the embedded IPv4 classified for the three embedding prefixes (`64:ff9b:1::/48` is refused whole). `192.0.0.0/24` is refused whole; `2001::/23` (outside `2001:db8::/32`) is no longer refused (it was only refused by Python's list). Every range edge (first, last, one before, one after) is a shared vector.

- **Bug 3 follow-up: malformed bracketed hosts raised ValueError (a 500), and a bare backslash got the userinfo message** (pytest `test_fix_target_urls.py` `test_create_rejects`/`test_patch_rejects_and_leaves_link_unchanged` for `http://[::1`, `http://[::1<U+00AD>]/`, `http://[::1]x/`, `http://[zz]/`, `https://example.com\path`, `https://paypal.com\evil.example`, plus the same rows in `test_shared_vectors.py` and vitest; failed before the fix).
  - Root cause: `urlsplit` and `.hostname` raise `ValueError` for an unterminated or invalid bracketed host, and `validate_url` did not catch it. Through the API that is an unhandled exception, so a 500 (the test client re-raised `ValueError: Invalid IPv6 URL`). Separately, a backslash in the netloc was always reported as "username or password" even with no `@`.
  - Fix: the urlsplit/hostname block is wrapped, and `ValueError` becomes 422 `url must be an absolute http(s) URL`. A backslash without an `@` now gets that message too; with an `@` it keeps the userinfo message. `bulk.ts` and the shared vectors mirror both.

- **Bug 3 follow-up: more default-ignorable code points still hid localhost and 127.0.0.1** (pytest `test_shared_vectors.py::test_target_url` for `http://local<U+2064>host/`, `http://127.0.0.1<U+E0100>/`, `http://127<U+180F>.0.0.1/`, `http://localhost<U+180F>/`, `http://127.0.0.1<U+1BCA0>/`, `http://127.0.0.1<U+2064>/` and the matching `test_fix_target_urls.py` cases; 6 failed before the fix, accepted with 201).
  - Root cause: the previous fix deleted only `stringprep.in_table_b1` code points. UTS46 (Node and browsers) also deletes U+2064, U+180F, U+1BCA0-1BCA3 and U+E0100-E01EF, which that RFC 3454 table (Unicode 3.2) predates. A one-off sweep of all code points in `http://local{c}host/`, `http://127.0.0.1{c}/`, `http://127{c}.0.0.1/` found 828 cases where Node resolves to localhost/127.0.0.1, of which Python accepted 492.
  - Fix: `_map_host` deletes every `Cf` (format) code point, U+034F, U+180B-180F, U+FE00-FE0F, U+E0100-E01EF and the old table B.1, then NFKC, casefold and the ideographic dots. It only feeds the checks; the stored URL is unchanged.

- **Bug 3 follow-up: the own-host redirect-loop check compared the unmapped host** (pytest `test_fix_target_urls.py` `test_own_host_spellings_are_a_loop_on_create` and `test_own_host_spellings_are_a_loop_in_bulk_and_patch` for `http://sho<U+00AD>.rt/`, `http://sho<U+3002>rt/`, `http://sho.rt<U+2064>/`, `http://sh%6f.rt/`, full-width `ｓｈｏ.ｒｔ`; 8 failed before the fix, accepted with 201; the existing `SHO.RT.` spelling already passed). Pre-existing, same root cause as the other host-mapping gaps.
  - Root cause: `validate_url` compared `hostname.rstrip('.').lower()` with the own hosts before any UTS46-style mapping, so a spelling a browser maps back to this service was accepted and became a redirect loop.
  - Fix: the own-host comparison uses the same `_map_host` as the local-address checks (own hosts are lower-cased and stripped of a trailing dot). Message unchanged. `bulk.ts` has no own-host check (the server stays the authority), so nothing to mirror there.

- **Bug 3 follow-up: invalid ports and non-IPv6 bracketed hosts were accepted** (pytest `test_shared_vectors.py::test_target_url` and `test_fix_target_urls.py` for `http://example.com:abc/`, `:99999`, `:65536`, `:-1`, Arabic-digit port, `http://[v1.x]/`, `http://[fe80::1%25eth0]/`; 7 vectors failed before the fix, accepted with 201; the frontend already rejected all of them).
  - Root cause: `validate_url` never read `parts.port` (it raises ValueError for a non-numeric or out-of-range port), and a bracketed host was only checked when it contained `:`, so IPvFuture (`[v1.x]`) and zone-id forms went through. Browsers reject all of these.
  - Fix: `parts.port` is read inside the existing try (ValueError becomes 422 `url must be an absolute http(s) URL`), and a bracketed host must parse as a plain IPv6 address (no zone id) or gets the same 422. Vectors added, including valid edge ports (`:0`, `:65535`, empty `:`).

- **Bug 3 follow-up: the own-host loop check mishandled IDN spellings** (pytest `test_fix_target_urls.py` `test_unicode_spelling_of_a_punycode_custom_domain_is_a_loop`, `test_punycode_spelling_of_a_unicode_own_host_is_a_loop`, `test_sharp_s_is_not_the_double_s_host`; all 3 failed before the fix).
  - Root cause: custom domains are stored as punycode (`domains.normalize_hostname`), but the loop check compared a hand-mapped (NFKC + casefold) URL host with the raw own hosts. So `https://bücher.example/` was accepted when `xn--bcher-kva.example` is ours (a loop), and the reverse failed too. The hand casefold also over-blocked: with own host `strasse.example`, `https://straße.example/` was refused although browsers resolve it to `xn--strae-oqa.example`, a different host (same for ς).
  - Fix: both the URL host and every own host (the BASE_URL host too) go through `_idna_form`: percent-decoding, ignorable-character deletion and ideographic dots, then `idna.encode(..., uts46=True, transitional=False)` lower-cased; if encoding raises, the earlier `_map_host` value is used, so nothing rejected before is accepted now. `_check_target_host` (local/private checks) is unchanged. `idna>=3.7` is now a direct dependency (it was already installed through httpx).

## Link password minimum 8, logout wording, session generation (2026-12-16)

- **Link password minimum raised to 8** (pytest `test_link_password_min.py` `test_create_needs_8_characters`, `test_patch_needs_8_characters`, `test_patch_with_a_short_password_keeps_the_old_one`, `test_bulk_rejects_only_the_short_password_item`; all 4 failed before the fix: a 7-character link password got 201/200 instead of 422).
  - Root cause: `schemas.LINK_PASSWORD_MIN` was 4 ("a light gate"), so create, PATCH and bulk items (which validate with `LinkCreate`) all accepted 4-7 character passwords, which are cheap to brute-force offline from a leaked hash.
  - Fix: `LINK_PASSWORD_MIN = 8` (max stays 128, spaces kept, nothing stripped). Only new passwords are checked: the unlock form and `protect.py` logic are unchanged (no `minlength`, empty still 400), so older links with a 4-7 character password still unlock (`test_an_existing_4_character_password_still_unlocks`). Existing tests that used 4-7 character link passwords (`test_m7_foundation.py` `test_password_and_max_clicks_bounds`, `test_patch_sets_and_removes_password_and_limit`, `test_cache_entry_carries_flags`, `test_flag_beats_password`, `test_protected_link_never_redirects_without_unlock`; `test_admin_moderation.py` two tests with `pw12pw`; `test_m8_foundation.py` `test_unlock_refuses_a_disabled_link_even_with_a_stale_cache_entry`) were updated to 8+ characters because the new rule rejects them by design, not because of a bug.
- **Frontend: link password minimum 8** (vitest: `linkLimits.test.ts` `passwordProblem` rejects/accepts cases, `bulk.test.ts` `row passwords` (7 characters flagged, 8 accepted, spaces counted and not trimmed, code points), `ShortenForm.test.tsx` `rejects a password that is one short of the minimum (7)`, `rejects 7 emoji ...`, `sends a password of exactly 8 characters ...`, `LinkActions.test.tsx` `rejects a 7-character password`; failed before the fix: 7-character passwords passed the client check and the messages said 4–128).
  - Root cause: the backend raises the minimum link password length from 4 to 8, but `frontend/src/linkLimits.ts` (`PW_MIN = 4`) and the copies in `ShortenForm.tsx` and `LinkActions.tsx` still used 4, so a 4–7 character password was accepted client-side and only failed after a round trip. Bulk had no password check at all (rows had no password field).
  - Fix: `PW_MIN = 8` in the one shared `passwordProblem` ("Password must be 8–128 characters."), which `ShortenForm`, `LinkActions` and now `bulk.ts` (`checkRows`, per-row, no trimming, empty means none) all use. Only new passwords are checked: "Keep current password" and "Remove password" stay unvalidated (new test `edits another field of a link with a password and keeps it, with no password sent`). Tests that used 4–7 character passwords were updated: ShortenForm `rejects a password that is too short ...` (message) and `counts characters like the server (an emoji is one)` (4 emoji became 8), LinkActions `sets a password on a link without one` (`letmein` became `letmein1`), `rejects a short password` and `changes an existing password` (message).
- **Same-second session revocation gap** (`test_session_gen.py`: `test_a_cookie_minted_in_the_same_second_as_revoke_all_is_rejected`, `test_a_cookie_minted_in_the_same_second_as_2fa_enable_is_rejected`, `test_a_cookie_with_the_wrong_gen_is_rejected`, `test_a_non_int_gen_is_rejected_not_a_500`, `test_a_pending_mfa_cookie_from_the_same_second_as_a_revoke_cannot_finish` and the gen-claim tests; 16 of 17 failed before the fix: no `users.session_gen` column, cookies carried no `gen`, and the same-second cookies came back 200).
  - Root cause: "log out everywhere" and 2FA enable compared the cookie's `iat` (whole seconds) with the floor of `sessions_valid_after`, so a cookie issued in the same second as the revocation survived it. The floor is deliberate (the cookie re-issued by the revoking request must survive), so the clock alone cannot tell the two apart.
  - Fix: migration 0009 adds `users.session_gen` (INTEGER NOT NULL, server default 0). Session and pending-MFA cookies carry a `gen` claim; a cookie whose gen differs from the user's is a 401 (a missing claim counts as 0, so cookies from before the deploy work until the next revocation; a non-int or bool gen is rejected). Revoke-all and 2FA enable bump it in SQL (`session_gen = session_gen + 1`, the row is refreshed afterwards, no RETURNING) and re-issue the current cookie with the new gen. `password_changed_at` / `sessions_valid_after` and their iat checks are unchanged; password change and reset do not bump the generation.
- **`test_init_db_stamps_head_for_current_dev_db` and `test_init_db_pre_revocation_create_all_db_is_stamped_0007_and_gets_the_column` changed** (`test_migrations.py`).
  - Root cause: both pinned the old sentinel and head. A DB with `sessions_valid_after` but no `session_gen` is now an 0008-era DB (stamp 0008, so 0009 adds the column), and head is 0009.
  - Fix: the first fakes a `session_gen` column (stamped head); new `test_init_db_pre_session_gen_create_all_db_is_stamped_0008_and_gets_the_column` covers the 0008 case; the second expects head 0009.

## Password change and reset bump the session generation (2026-12-16)

- **Same-second gap for password change and reset** (`test_session_gen_passwords.py`: `test_a_cookie_minted_in_the_same_second_as_a_password_change_is_rejected`, `test_the_cookie_reissued_by_change_password_carries_the_new_gen_and_works`, `test_a_password_change_and_a_reset_each_bump_session_gen_by_one`, `test_a_cookie_minted_in_the_same_second_as_a_password_reset_is_rejected`, `test_reset_keeps_the_verified_stamp_and_the_new_hash_alongside_the_bump`, `test_a_pending_mfa_cookie_from_before_a_reset_is_rejected_even_in_the_same_second`; all 6 failed before the fix: the same-second cookies came back 200, session_gen stayed 0).
  - Root cause: only "log out everywhere" and 2FA enable bumped `users.session_gen`. A password change or reset relied on the whole-second `iat` vs `password_changed_at` floor, which by design lets a cookie issued in the same second as the change through, so a stolen cookie minted in that second survived the very change meant to evict it (the same applies to a pending-MFA cookie across a reset).
  - Fix: `_set_password` becomes one SQL UPDATE that sets `password_hash`, `password_changed_at` and `session_gen = session_gen + 1` (reset also sets `email_verified_at` in it when unset), then refreshes the ORM row. Change-password re-issues this device's cookie with the new gen; reset still issues none. The `password_changed_at` iat check is kept as a second layer.
- **`test_password_change_invalidates_older_sessions_but_not_the_same_second` changed** (`test_m8_foundation.py`, renamed `test_password_change_invalidates_older_sessions_by_the_clock_floor`).
  - Root cause: it asserted that a cookie issued in the same second as `password_changed_at` survives. That tolerance was only there for the cookie re-issued by the change itself, which now carries the new gen. The test writes `password_changed_at` straight to the DB without a bump, so it still exercises the clock floor; the same-second assertion is now covered by the gen tests above.
  - Fix: the test keeps the floor checks (same-second cookie passes when the DB write has no gen bump, 5 seconds ahead rejects, older floor accepts) and is renamed to say it covers the iat floor only.
- **`test_a_password_change_does_not_touch_session_gen` inverted** (`test_session_gen.py`, now `test_a_password_change_bumps_session_gen_and_reissues_the_cookie`).
  - Root cause: it pinned the old design decision that password change leaves session_gen at 0.
  - Fix: expects gen 1 in the database and in the re-issued cookie, and the re-issued cookie still works.
- **One unreproduced failure in the same-second tests** (1 of 77 in one run of test_session_gen_passwords.py + test_session_gen.py + test_m8_foundation.py at a70412c; output not captured; 253 later runs, including under CPU load, all passed)
  - Root cause: not confirmed. Most likely a second-boundary straddle: _start_of_second() only guarantees half a second, and the widest window (test_a_pending_mfa_cookie_from_before_a_reset_is_rejected_even_in_the_same_second) holds an Argon2 login plus the reset's Argon2 hash, so the iat >= floor guard can fail.
  - Fix: pending-MFA cookies in the same-second tests are minted directly (`mint_pending`), so no Argon2 login sits in the window. Every same-second test (revoke-all, 2FA enable, pending-MFA after revoke, password change, reset, pending-MFA after reset) now runs through `until_same_second`: each attempt registers a fresh user, realigns with `_start_of_second()`, mints and revokes, and only asserts the 401 on an attempt where `iat >= floor` held; if the second turned over it returns without asserting and retries (3 attempts, then `pytest.fail`). The real-login pending cookie's `gen` claim is checked in its own untimed test.

## CI smoke test link password (2026-12-16)

- **CI docker smoke test failed with 422 after the link password minimum became 8** (GitHub Actions run 49706781026 (a6022f1) and 49718061937 (aae0c52), docker job, step "Build images and smoke-test the stack"; failed: `curl: (22) The requested URL returned error: 422` on `POST /api/v1/links` with `"password":"ci-pass"`).
  - Root cause: the smoke script in .github/workflows/ci.yml creates a protected link with the 7-character password `ci-pass`; `LINK_PASSWORD_MIN` was raised from 4 to 8, so the create is rejected by design. ./scripts/run_tests.sh does not run the docker smoke test, so the local suites stayed green.
  - Fix: the smoke password is now `ci-pass-1` (create and the matching unlock); the wrong-password check is unchanged.
