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

- Test: unknown — one full `pytest -q` run after commit ccadb45 reported `1 failed, 260 passed`; the run only printed the summary line, so the test name was not captured.
- Error: not captured.
- Root cause: not found. 13 further full-suite runs and 25 runs of the timing-sensitive files (test_vercel, test_clicks, test_analytics, test_edit_delete) all passed. Likely a timing-dependent test (click flush / background task).
- Status: UNRESOLVED (flaky, rare). Next time it appears, capture with `pytest -rf`.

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

_(feature A: test failures and notes go here)_

## M7 B — Password-protected and max-click links

_(feature B: test failures and notes go here)_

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

_(feature D: test failures and notes go here)_
