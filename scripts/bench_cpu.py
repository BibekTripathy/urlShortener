"""Server CPU per cached redirect, per container, for a running docker compose stack.

Why this exists: on a small machine the load generator shares the CPU with the stack, so
req/s (scripts/bench.py) partly measures the *client*. CPU time spent by the server
containers per redirect doesn't depend on how fast the client is, so it shows what the Go
redirector actually saves.

How: read each container's cumulative CPU counter from the host's cgroup filesystem before
and after a redirect-only load run (same client as bench.py), divide by the number of
redirects. Linux host only; cgroup v1 (cpuacct) and v2 (cpu.stat) are both supported.

usage: backend/.venv/bin/python scripts/bench_cpu.py <compose-project> [base_url] [seconds]
"""

import multiprocessing as mp
import secrets
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The same client loop as the req/s benchmark (scripts/ isn't a package, hence the path).
from bench import run_proc

PROCS, CONNS = 4, 16
CGROUP = Path("/sys/fs/cgroup")


def cpu_ns(container_id: str) -> int:
    """Total CPU time (ns) the container has used since it started."""
    v1 = CGROUP / "cpuacct" / "docker" / container_id / "cpuacct.usage"
    if v1.exists():
        return int(v1.read_text())
    # cgroup v2: the path depends on Docker's cgroup driver (systemd vs cgroupfs).
    for v2 in (CGROUP / "system.slice" / f"docker-{container_id}.scope" / "cpu.stat",
               CGROUP / "docker" / container_id / "cpu.stat"):
        if v2.exists():
            usec = next(line for line in v2.read_text().splitlines()
                        if line.startswith("usage_usec"))
            return int(usec.split()[1]) * 1000
    raise SystemExit(f"no cgroup CPU counter found for container {container_id[:12]}")


def containers(project: str) -> dict[str, str]:
    out = subprocess.run(
        ["docker", "ps", "--filter", f"label=com.docker.compose.project={project}",
         "--format", "{{.Names}} {{.ID}}", "--no-trunc"],
        capture_output=True, text=True, check=True,
    ).stdout
    found = dict(line.split() for line in out.splitlines())
    if not found:
        raise SystemExit(f"no running containers for compose project {project!r}")
    return found


def main() -> None:
    project = sys.argv[1]
    base = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:8080"
    secs = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
    ids = containers(project)

    api = httpx.Client(base_url=base, headers={"X-Requested-With": "XMLHttpRequest"})
    api.post("/api/v1/auth/register", json={
        "email": f"cpu-{uuid.uuid4().hex[:12]}@example.com",
        "password": secrets.token_urlsafe(16),
    }).raise_for_status()
    code = api.post("/api/v1/links", json={"url": "https://example.com/cpu"}).json()["code"]
    for _ in range(50):  # warm up: the link is cached (and on the Go fast path) from here on
        httpx.get(f"{base}/{code}")

    before = {name: cpu_ns(cid) for name, cid in ids.items()}
    q = mp.Queue()
    procs = [mp.Process(target=run_proc, args=(base, secs, CONNS, f"/{code}", 302, q))
             for _ in range(PROCS)]
    for p in procs:
        p.start()
    n = errors = 0
    for _ in procs:
        latencies, errs, _fast = q.get()
        n += len(latencies)
        errors += errs
    for p in procs:
        p.join()
    # Clicks are buffered and written by the API's flusher every 2 s: wait so that work is
    # counted too (it is part of what a redirect costs).
    time.sleep(3)
    after = {name: cpu_ns(cid) for name, cid in ids.items()}

    print(f"{n:,} redirects in {secs:.0f}s ({n / secs:,.0f} req/s), {errors} errors\n")
    print("| Container | CPU ms | µs per redirect |\n|---|---|---|")
    total = 0.0
    for name in sorted(ids):
        ms = (after[name] - before[name]) / 1e6
        total += ms
        print(f"| {name} | {ms:,.0f} | {ms / n * 1000:,.0f} |")
    print(f"| **all** | {total:,.0f} | {total / n * 1000:,.0f} |")


if __name__ == "__main__":
    main()
