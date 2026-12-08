# Load benchmark

What changed (M7 C): in the Docker deploy, short-code requests go nginx → **Go redirector**,
which answers a cached plain redirect straight from Redis and proxies everything else to
FastAPI. Before, nginx sent every short code to FastAPI.

Method. Both stacks ran on the same machine (4 CPUs, 15 GB), one after the other, from the
same images and the same commands:
- `before` = the `dev` branch (2c5b453), `after` = this branch;
- throughput / latency: `backend/.venv/bin/python scripts/bench.py http://localhost:8080 10 4 16 --label <name>`
  (4 client processes × 16 keep-alive connections, 10 s per endpoint, after 50 warm-up
  requests, so the benchmarked link is cached);
- server CPU: `backend/.venv/bin/python scripts/bench_cpu.py <compose-project>` (same client,
  redirect only; reads each container's CPU counter from the host's cgroups).

**Read req/s with care.** The load generator (4 Python processes) shares the 4 CPUs with the
stack and is itself a ceiling: `/healthz`, a Python endpoint that does nothing, tops out at
~1,700–1,900 req/s in *both* runs. After M7 C the redirect reaches that same ceiling, so its
req/s understates the gain. Server CPU per redirect doesn't depend on the client and is the
better measure of what the Go service saves.

## Summary

| `GET /{code}` (cached redirect) | before | after | change |
|---|---|---|---|
| req/s (`bench.py`: 4 samples before, 3 after) | 1,535 – 1,617 (mean 1,587) | 1,674 – 1,909 (mean 1,806) | about +14 %, client-bound |
| p50 latency | 30 – 32 ms | 21 – 23 ms | about −30 % |
| app-tier CPU per redirect (FastAPI, or redirector + FastAPI) | 845 – 897 µs | 259 – 316 µs | about 3× less |
| whole-stack CPU per redirect (nginx, app, Redis, Postgres) | 1,029 – 1,097 µs | 448 – 528 µs | about 2× less |
| errors | 0 | 0 | |

An earlier "before" run on 2026-12-07, on the same sandbox before it was restarted onto a
different host, gave 1,213 req/s (p50 38.7 ms) for the redirect and 1,443 req/s for
`/healthz`. It isn't compared here: both stacks have to be measured on the same machine.

## Throughput and latency

### before

`dev` branch: every short-code request goes nginx → FastAPI.

<!-- BENCH:before:START -->
_2026-12-08 03:14 UTC · docker compose on one machine (client shares the CPU) · 4 client processes × 16 connections · 10s per endpoint · redirects answered by the Go fast path: 0% · clicks recorded for the benchmarked link: 15,402_

| Endpoint | req/s | p50 ms | p95 ms | p99 ms | requests | errors |
|---|---|---|---|---|---|---|
| `GET /healthz` (baseline, no I/O) | 1,855 | 21.8 | 101.3 | 162.4 | 18,550 | 0 |
| `GET /{code}` redirect | 1,535 | 32.0 | 104.4 | 170.6 | 15,352 | 0 |
<!-- BENCH:before:END -->

### after

This branch: short codes go nginx → Go redirector (cache hit: answered from Redis; anything
else: proxied to FastAPI).

<!-- BENCH:after:START -->
_2026-12-08 03:10 UTC · docker compose on one machine (client shares the CPU) · 4 client processes × 16 connections · 10s per endpoint · redirects answered by the Go fast path: 100% · clicks recorded for the benchmarked link: 16,787_

| Endpoint | req/s | p50 ms | p95 ms | p99 ms | requests | errors |
|---|---|---|---|---|---|---|
| `GET /healthz` (baseline, no I/O) | 1,707 | 23.5 | 113.2 | 186.4 | 17,068 | 0 |
| `GET /{code}` redirect | 1,674 | 23.2 | 114.7 | 196.5 | 16,737 | 0 |
<!-- BENCH:after:END -->

Other "after" samples of the redirect on the same machine: 1,909 and 1,834 req/s (p50 20.9 and
21.8 ms). Other "before" samples: 1,607, 1,589 and 1,617 req/s (p50 30.0 – 32.1 ms).

## Server CPU per redirect

`scripts/bench_cpu.py`, 10 s of redirect load, two runs per stack (two earlier runs with the
same method gave 1,056 / 1,097 µs before and 495 / 528 µs after for the whole stack). CPU ms = the CPU time each
container used during the run (plus 3 s for the click flusher to write the buffered clicks,
which is part of what a redirect costs).

before (`dev`, nginx → FastAPI):

| Container | run 1: CPU ms | µs per redirect | run 2: CPU ms | µs per redirect |
|---|---|---|---|---|
| api (FastAPI, 4 workers) | 13,509 | 845 | 13,596 | 886 |
| web (nginx) | 1,268 | 79 | 1,502 | 98 |
| redis | 1,210 | 76 | 1,196 | 78 |
| db (Postgres) | 467 | 29 | 478 | 31 |
| **all** | 16,453 | **1,029** | 16,772 | **1,093** |
| redirects | 15,995 (1,600 req/s) | | 15,347 (1,535 req/s) | |

after (nginx → Go redirector, FastAPI only for misses and the click flusher):

| Container | run 1: CPU ms | µs per redirect | run 2: CPU ms | µs per redirect |
|---|---|---|---|---|
| redirector (Go) | 4,373 | 235 | 4,450 | 250 |
| api (FastAPI: click flusher) | 445 | 24 | 697 | 39 |
| web (nginx) | 2,017 | 108 | 2,077 | 117 |
| redis | 988 | 53 | 992 | 56 |
| db (Postgres) | 501 | 27 | 527 | 30 |
| **all** | 8,324 | **448** | 8,744 | **492** |
| redirects | 18,600 (1,860 req/s) | | 17,773 (1,777 req/s) | |

Before, FastAPI used ~13.5 CPU-seconds per 10 s, about 1.35 of the 4 cores, and the client
used most of the rest. After, the redirector needs ~0.44 cores for more redirects. That
headroom is what a dedicated server (or a client on another machine) would turn into req/s.
nginx and Postgres cost slightly more per redirect after: nginx handles more requests per
second, and the flusher writes more click rows.
