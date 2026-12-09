#!/usr/bin/env bash
# Runs backend + frontend + redirector and CLI (Go) tests, stores the reports in results/, writes
# results/SUMMARY.md and refreshes the test table in README.md. Uses only the project venv,
# local node_modules and the Go toolchain (the Go suite is skipped when `go` is missing).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/results"

cd "$ROOT/backend"
[ -d .venv ] || uv venv -q .venv
uv sync -q
.venv/bin/pytest -q -rf --junitxml="$ROOT/results/backend-junit.xml"; BE=$?

cd "$ROOT/frontend"
[ -d node_modules ] || npm ci --silent
npx vitest run; FE=$?

cd "$ROOT/redirector"
GO_REPORT="$ROOT/results/redirector-go-test.json"
if command -v go > /dev/null; then
  # -json: one event per line, parsed by summarize.py (no extra tools such as gotestsum).
  # -count=1: never report cached results as a fresh run.
  go test -count=1 -json ./... > "$GO_REPORT"; GO=$?
  [ $GO -eq 0 ] && echo "redirector: go test passed" || echo "redirector: go test FAILED (see $GO_REPORT)"
else
  echo "redirector: 'go' not installed, skipping the Go tests"
  rm -f "$GO_REPORT"; GO=0
fi

cd "$ROOT/cli"
CLI_REPORT="$ROOT/results/cli-go-test.json"
if command -v go > /dev/null; then
  # Same pattern as the redirector: -json for summarize.py, -count=1 to defeat the test cache.
  go test -count=1 -json ./... > "$CLI_REPORT"; CLI=$?
  [ $CLI -eq 0 ] && echo "cli: go test passed" || echo "cli: go test FAILED (see $CLI_REPORT)"
else
  echo "cli: 'go' not installed, skipping the CLI tests"
  rm -f "$CLI_REPORT"; CLI=0
fi

"$ROOT/backend/.venv/bin/python" "$ROOT/scripts/summarize.py" "$ROOT"
exit $(( BE || FE || GO || CLI ))
