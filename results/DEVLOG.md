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
