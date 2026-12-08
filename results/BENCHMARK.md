# Load benchmark

`GET /healthz` is answered by the Python API in both runs (a no-I/O baseline for one Python
request). `GET /{code}` is a cached redirect of one link: before M7 C, nginx sent it to the
Python API; after, the Go redirector answers it from Redis (the API only sees cache misses).
Both runs use the same machine, the same client settings and the same command; each block is
written by `backend/.venv/bin/python scripts/bench.py http://localhost:8080 10 4 16 --label <name>`.

The machine has 4 CPUs shared by the whole compose stack **and** the load generator (4 Python
client processes), so absolute numbers are lower than on a dedicated box and the client itself
is part of the ceiling: read them as a before/after comparison, not as capacity.

## before

`dev` branch before M7 C: every short-code request goes nginx → FastAPI.

<!-- BENCH:before:START -->
_2026-12-07 · docker compose on one machine (client shares the CPU) · 4 client processes × 16 connections · 10s per endpoint · redirects answered by the Go fast path: – (no redirector yet) · a second sample of the redirect gave 1,236 req/s_

| Endpoint | req/s | p50 ms | p95 ms | p99 ms | requests | errors |
|---|---|---|---|---|---|---|
| `GET /healthz` (baseline, no I/O) | 1,443 | 26.5 | 133.3 | 215.0 | – | 0 |
| `GET /{code}` redirect | 1,213 | 38.7 | 141.7 | 224.6 | – | 0 |
<!-- BENCH:before:END -->

## after

M7 C: short codes go nginx → Go redirector (cache hit: answered from Redis; anything else:
proxied to FastAPI).

<!-- BENCH:after:START -->
_To be filled by the lead after merging: run the command above with `--label after` on the
same machine (it replaces this block)._
<!-- BENCH:after:END -->
