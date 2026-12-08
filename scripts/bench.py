"""Load benchmark against a running stack.

The client runs in several processes so the load generator isn't the bottleneck.

usage: backend/.venv/bin/python scripts/bench.py [base_url] [seconds] [procs] [conns_per_proc]
                                                 [--label before|after|...]

Without --label the results are only printed (handy for a quick sanity run). With --label,
results/BENCHMARK.md keeps one block per label (between <!-- BENCH:<label>:START/END -->
markers) and only that block is replaced, so a "before" and an "after" run sit side by side.
"""

import argparse
import asyncio
import multiprocessing as mp
import os
import re
import secrets
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

OUT = Path(__file__).resolve().parent.parent / "results" / "BENCHMARK.md"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("base", nargs="?", default="http://localhost:8080")
    p.add_argument("seconds", nargs="?", type=float, default=10)
    p.add_argument("procs", nargs="?", type=int, default=max(2, (os.cpu_count() or 4) // 2))
    p.add_argument("conns", nargs="?", type=int, default=16, help="connections per process")
    p.add_argument("--label", help="write results/BENCHMARK.md's block for this label")
    return p.parse_args()


def run_proc(base: str, secs: float, conns: int, path: str, expect: int, q) -> None:
    async def main():
        lat, errs, fast = [], 0, 0
        lim = httpx.Limits(max_connections=conns, max_keepalive_connections=conns)
        async with httpx.AsyncClient(base_url=base, limits=lim, timeout=10) as c:
            end = time.perf_counter() + secs

            async def worker():
                nonlocal errs, fast
                while time.perf_counter() < end:
                    t = time.perf_counter()
                    r = await c.get(path)
                    lat.append((time.perf_counter() - t) * 1000)
                    errs += r.status_code != expect
                    # Set only by the Go redirector's cache-hit path (Docker deploy).
                    fast += r.headers.get("x-served-by") == "redirector"

            await asyncio.gather(*(worker() for _ in range(conns)))
        q.put((lat, errs, fast))

    asyncio.run(main())


def bench(args: argparse.Namespace, path: str, expect: int) -> dict:
    q = mp.Queue()
    ps = [mp.Process(target=run_proc, args=(args.base, args.seconds, args.conns, path, expect, q))
          for _ in range(args.procs)]
    for p in ps:
        p.start()
    lat, errs, fast = [], 0, 0
    for _ in ps:
        l_, e, f = q.get()
        lat += l_
        errs += e
        fast += f
    for p in ps:
        p.join()
    lat.sort()
    pct = lambda p: lat[min(len(lat) - 1, int(len(lat) * p))]
    return {"n": len(lat), "rps": len(lat) / args.seconds, "errs": errs, "fast": fast,
            "p50": pct(.5), "p95": pct(.95), "p99": pct(.99)}


def write_block(label: str, body: str) -> None:
    """Replace this label's block in BENCHMARK.md, or append a new section for it."""
    start, end = f"<!-- BENCH:{label}:START -->", f"<!-- BENCH:{label}:END -->"
    block = f"{start}\n{body}\n{end}"
    text = OUT.read_text() if OUT.exists() else "# Load benchmark\n"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(text):
        text = pattern.sub(lambda _: block, text)
    else:
        text = text.rstrip("\n") + f"\n\n## {label}\n\n{block}\n"
    OUT.write_text(text)


if __name__ == "__main__":
    args = parse_args()
    # Creating links requires a logged-in session (cookie) plus the CSRF header.
    api = httpx.Client(base_url=args.base, headers={"X-Requested-With": "XMLHttpRequest"})
    creds = {"email": f"bench-{uuid.uuid4().hex[:12]}@example.com",
             "password": secrets.token_urlsafe(16)}
    api.post("/api/v1/auth/register", json=creds).raise_for_status()
    r = api.post("/api/v1/links", json={"url": "https://example.com/bench"})
    r.raise_for_status()
    code = r.json()["code"]
    for _ in range(50):
        httpx.get(f"{args.base}/{code}")

    rows, fast_share = [], 0.0
    for label, path, expect in [("`GET /healthz` (baseline, no I/O)", "/healthz", 200),
                                ("`GET /{code}` redirect", f"/{code}", 302)]:
        s = bench(args, path, expect)
        rows.append(f"| {label} | {s['rps']:,.0f} | {s['p50']:.1f} | {s['p95']:.1f} | "
                    f"{s['p99']:.1f} | {s['n']:,} | {s['errs']} |")
        if path != "/healthz":
            fast_share = s["fast"] / max(1, s["n"])
    time.sleep(3)  # clicks are flushed to the DB in batches
    clicks = api.get(f"/api/v1/links/{code}").json()["clicks"]

    table = "\n".join([
        "| Endpoint | req/s | p50 ms | p95 ms | p99 ms | requests | errors |",
        "|---|---|---|---|---|---|---|", *rows])
    note = (f"_{datetime.now(UTC):%Y-%m-%d %H:%M UTC} · docker compose on one machine "
            f"(client shares the CPU) · {args.procs} client processes × {args.conns} connections · "
            f"{args.seconds:.0f}s per endpoint · redirects answered by the Go fast path: "
            f"{fast_share:.0%} · clicks recorded for the benchmarked link: {clicks:,}_")
    print(note, table, sep="\n\n")
    if args.label:
        write_block(args.label, f"{note}\n\n{table}")
        print(f"\nwrote the '{args.label}' block of {OUT}")
