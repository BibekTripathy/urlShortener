"""Turn the test reports in results/ into SUMMARY.md and update the README block.

JUnit XML for pytest and vitest; `go test -json` output for the redirector and the CLI.
"""

import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

root = Path(sys.argv[1])
results = root / "results"
suites = {
    "Backend (pytest)": "backend-junit.xml",
    "Frontend (vitest)": "frontend-junit.xml",
    "Redirector (go test)": "redirector-go-test.json",
    "CLI (go test)": "cli-go-test.json",
}


def junit_counts(f: Path, name: str, failures: list[str]) -> tuple[int, int, int, float]:
    total = fail = skip = 0
    secs = 0.0
    for case in ET.parse(f).getroot().iter("testcase"):
        total += 1
        secs += float(case.get("time") or 0)
        if case.find("failure") is not None or case.find("error") is not None:
            fail += 1
            failures.append(f"- `{name}` {case.get('classname')}::{case.get('name')}")
        elif case.find("skipped") is not None:
            skip += 1
    return total, fail, skip, secs


def go_counts(f: Path, name: str, failures: list[str]) -> tuple[int, int, int, float]:
    """`go test -json` emits one event per line. A test's final event has Action pass, fail
    or skip. Subtests ("TestX/case") are reported like tests, and so is their parent, so
    only leaves are counted (as pytest counts each parametrized case once). Time is the
    sum of the package run times, which include the parents."""
    outcome: dict[tuple[str, str], str] = {}
    secs = 0.0
    failed_pkgs = set()
    for line in f.read_text().splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue  # e.g. a build error printed outside the JSON stream
        action, pkg, test = ev.get("Action"), ev.get("Package", ""), ev.get("Test")
        if action not in ("pass", "fail", "skip"):
            continue
        if test:
            outcome[(pkg, test)] = action
        else:  # the package itself
            secs += float(ev.get("Elapsed") or 0)
            if action == "fail":
                failed_pkgs.add(pkg)
    leaves = {k: v for k, v in outcome.items()
              if not any(o[0] == k[0] and o[1].startswith(k[1] + "/") for o in outcome)}
    failed = sorted(k for k, v in leaves.items() if v == "fail")
    skip = sum(v == "skip" for v in leaves.values())
    failures += [f"- `{name}` {pkg}::{test}" for pkg, test in failed]
    # A package can fail without a failing test (build error, panic in TestMain, ...): count
    # it as one failed "test" so the row can't show green.
    broken = sorted(failed_pkgs - {pkg for pkg, _ in failed})
    failures += [f"- `{name}` {pkg} (package failed: build error or panic)" for pkg in broken]
    return len(leaves) + len(broken), len(failed) + len(broken), skip, secs


rows, failures = [], []
for name, fname in suites.items():
    f = results / fname
    if not f.exists():
        rows.append(f"| {name} | – | – | – | – | not run |")
        continue
    counts = go_counts if fname.endswith(".json") else junit_counts
    total, fail, skip, secs = counts(f, name, failures)
    status = "✅ pass" if fail == 0 else "❌ fail"
    rows.append(f"| {name} | {total} | {total - fail - skip} | {fail} | {secs:.2f}s | {status} |")

stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
table = "\n".join([
    f"_Last run: {stamp}_",
    "",
    "| Suite | Tests | Passed | Failed | Time | Status |",
    "|---|---|---|---|---|---|",
    *rows,
    *(["", "**Failures**", *failures] if failures else []),
])

(results / "SUMMARY.md").write_text(f"# Test results\n\n{table}\n\nRaw reports: "
                                    + ", ".join(f"[{v}]({v})" for v in suites.values()) + "\n")

readme = root / "README.md"
text = readme.read_text()
block = f"<!-- TESTS:START -->\n{table}\n<!-- TESTS:END -->"
text = re.sub(r"<!-- TESTS:START -->.*?<!-- TESTS:END -->", lambda _: block, text,
              flags=re.DOTALL)
readme.write_text(text)
print(table)
