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
