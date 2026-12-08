"""M8 E: Prometheus /metrics. Registration rules, auth, every metric moving from its hook,
bounded labels, and the multiprocess merge across real processes."""

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import link_id, login_as, make_client, make_settings, register
from fastapi import BackgroundTasks
from prometheus_client import CollectorRegistry
from sqlalchemy import update

from app import email as mail
from app import metrics, observability
from app.cache import link_key
from app.clicks import flush
from app.models import Link
from app.ratelimit import MemoryRateLimiter

TOKEN = "scrape-token-" + "x" * 20
LINKS = "/api/v1/links"
BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
async def mclient(tmp_path):
    """A client on an app whose /metrics is enabled."""
    async with make_client(make_settings(tmp_path, metrics_token=TOKEN)) as c:
        yield c


def value(c, name: str, **labels) -> float:
    """One sample from the app's own registry (0 when the series does not exist yet)."""
    got = c.app.state.metrics.registry.get_sample_value(name, labels)
    return got or 0.0


def bearer(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


# --- registration and auth ----------------------------------------------------------------------

async def test_no_metrics_route_without_a_token(client):
    assert client.app.state.metrics is None
    r = await client.get("/metrics", headers=bearer())
    assert r.status_code == 404  # no route: the /{code} redirect answers "not found"
    assert all(getattr(route, "path", "") != "/metrics" for route in client.app.routes)


async def test_no_metrics_on_vercel_and_it_says_why(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="shrt")
    s = make_settings(tmp_path, metrics_token=TOKEN, vercel=True, auto_create_tables=True)
    async with make_client(s) as c:
        assert (await c.get("/metrics", headers=bearer())).status_code == 404
        assert c.app.state.metrics is None
    assert "metrics disabled on Vercel" in caplog.text and "structured logs" in caplog.text


async def test_missing_or_wrong_token_is_401(mclient):
    for headers in (
        {}, bearer("wrong"), bearer(TOKEN[:-1]), bearer(TOKEN + "x"), bearer(""),
        {"Authorization": TOKEN}, {"Authorization": f"Basic {TOKEN}"},
    ):
        r = await mclient.get("/metrics", headers=headers)
        assert r.status_code == 401, headers
        assert r.headers["www-authenticate"] == "Bearer"


async def test_token_gives_prometheus_text(mclient):
    r = await mclient.get("/metrics", headers=bearer())
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert "# TYPE shrt_redirects_total counter" in r.text
    assert "# TYPE shrt_http_request_duration_seconds histogram" in r.text


async def test_metrics_is_not_in_the_openapi_schema(mclient):
    schema = (await mclient.get("/openapi.json")).json()
    assert "/metrics" not in schema["paths"]


async def test_token_is_compared_in_constant_time(monkeypatch, mclient):
    seen = []
    real = observability.hmac.compare_digest
    monkeypatch.setattr(
        observability.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b)
    )
    await mclient.get("/metrics", headers=bearer("anything"))
    assert seen


# --- every metric moves --------------------------------------------------------------------------

async def test_request_duration_histogram_by_route_template(mclient):
    await mclient.get("/api/v1/auth/me")
    await mclient.get("/api/v1/auth/me")
    await mclient.get("/some/unmatched/path")
    lbl = {"method": "GET", "route": "/api/v1/auth/me", "status_class": "4xx"}
    assert value(mclient, "shrt_http_request_duration_seconds_count", **lbl) == 2
    assert value(mclient, "shrt_http_request_duration_seconds_sum", **lbl) > 0
    unmatched = {"method": "GET", "route": "unmatched", "status_class": "4xx"}
    assert value(mclient, "shrt_http_request_duration_seconds_count", **unmatched) == 1


async def test_redirect_outcomes_and_cache_lookups_from_real_requests(tmp_path):
    async with make_client(make_settings(tmp_path, metrics_token=TOKEN)) as c:
        await login_as(c)
        for alias in ("mhit01", "mgone1", "mflag1", "mlock1"):
            r = await c.post(LINKS, json={"url": f"https://example.com/{alias}", "alias": alias,
                                          **({"password": "open sesame"} if alias == "mlock1" else {})})
            assert r.status_code == 201

        await c.get("/mhit01")  # cache warm: hit
        await c.app.state.cache.delete(link_key("sho.rt", "mhit01"))
        await c.get("/mhit01")  # DB fallback: miss
        await c.get("/nothere")  # 404
        await c.delete(f"{LINKS}/mgone1")
        await c.get("/mgone1")  # 410
        lid = await link_id(c.app, "mflag1")
        async with c.app.state.db.sessionmaker() as s:
            from datetime import UTC, datetime

            await s.execute(update(Link).where(Link.id == lid).values(
                flagged_at=datetime.now(UTC), flag_reason="x"))
            await s.commit()
        await c.app.state.cache.delete(link_key("sho.rt", "mflag1"))
        await c.get("/mflag1")  # 403
        await c.post("/mlock1", data={"password": "open sesame"})  # unlock

        for outcome in ("hit", "miss", "404", "410", "403", "unlock"):
            assert value(c, "shrt_redirects_total", outcome=outcome) == 1, outcome
        # lookups: hit (mhit01), miss (mhit01 after the delete), the unknown code's miss and
        # more from the other links; the hit/miss labels are what the ratio is built from
        assert value(c, "shrt_cache_lookups_total", result="hit") >= 1
        assert value(c, "shrt_cache_lookups_total", result="miss") >= 2


async def test_click_flush_batch_size_and_lag_from_a_real_flush(tmp_path):
    s = make_settings(tmp_path, metrics_token=TOKEN, click_flush_seconds=3600)
    async with make_client(s) as c:
        await login_as(c)
        await c.post(LINKS, json={"url": "https://example.com/f", "alias": "flush1"})
        for _ in range(3):
            await c.get("/flush1")
        assert value(c, "shrt_click_flush_batch_size_count") == 0  # nothing written yet
        await flush(c.app.state.clicks, c.app.state.db.sessionmaker)
        assert value(c, "shrt_click_flush_batch_size_count") == 1
        assert value(c, "shrt_click_flush_batch_size_sum") == 3
        assert value(c, "shrt_click_flush_lag_seconds_count") == 1


def test_click_flush_hook_without_events_skips_the_lag(mclient):
    observability.click_flush(0, None)
    assert value(mclient, "shrt_click_flush_batch_size_count") == 1
    assert value(mclient, "shrt_click_flush_lag_seconds_count") == 0
    observability.click_flush(10, 2.5)
    assert value(mclient, "shrt_click_flush_lag_seconds_sum") == 2.5


def test_threat_scan_hook(mclient):
    observability.threat_scan(scanned=10, flagged=2, unflagged=1, errors=3, partial=True)
    observability.threat_scan(scanned=5, flagged=0, unflagged=0, errors=0, partial=False)
    for result, want in (("runs", 2), ("partial", 1), ("scanned", 15), ("flagged", 2),
                         ("unflagged", 1), ("errors", 3)):
        assert value(mclient, "shrt_threat_scan_total", result=result) == want, result


async def test_threat_scan_from_the_cron_endpoint(tmp_path):
    s = make_settings(tmp_path, metrics_token=TOKEN, cron_secret="cron-secret-value-1")
    async with make_client(s) as c:
        r = await c.get("/api/v1/internal/threats/refresh",
                        headers={"Authorization": "Bearer cron-secret-value-1"})
        assert r.status_code == 200
        assert value(c, "shrt_threat_scan_total", result="runs") == 1


async def test_email_failures_by_kind(mclient):
    class Broken:
        delivers = True

        async def send(self, m):
            raise RuntimeError("down")

    tasks = BackgroundTasks()
    mail.send_in_background(tasks, Broken(), mail.build("verify", "a@example.com", "S", ["B"]))
    mail.send_in_background(tasks, Broken(), mail.build("reset", "a@example.com", "S", ["B"]))
    mail.send_in_background(tasks, Broken(), mail.build("reset", "a@example.com", "S", ["B"]))
    await tasks()
    assert value(mclient, "shrt_email_send_failures_total", kind="verify") == 1
    assert value(mclient, "shrt_email_send_failures_total", kind="reset") == 2


def test_email_kind_label_is_bounded(mclient):
    observability.email_failed("Not A Kind!!" + "x" * 100)
    assert value(mclient, "shrt_email_send_failures_total", kind="other") == 1


async def test_rate_limiter_wrapper_counts_rejections_only(mclient):
    limiter = observability.observe_limiter(MemoryRateLimiter(2), "report")
    assert [await limiter.allow("k") for _ in range(4)] == [True, True, False, False]
    assert value(mclient, "shrt_rate_limit_rejections_total", limiter="report") == 2
    assert limiter.limit == 2  # attributes of the real limiter stay reachable


async def test_rate_limit_rejection_from_a_real_flow(tmp_path):
    s = make_settings(tmp_path, metrics_token=TOKEN, login_rate_limit_per_minute=2)
    async with make_client(s) as c:
        await register(c, "rl@example.com")
        codes = []
        for _ in range(4):
            r = await c.post("/api/v1/auth/login",
                             json={"email": "rl@example.com", "password": "bad bad bad"})
            codes.append(r.status_code)
        assert 429 in codes
        assert value(c, "shrt_rate_limit_rejections_total", limiter="auth") >= 1


# --- bounded labels --------------------------------------------------------------------------------

async def test_labels_stay_bounded_under_hostile_input(mclient):
    for i in range(30):
        await mclient.get(f"/random/path/{i}?q={i}")
    for method in ("FOO", "BAR", "PROPFIND", "TRACE"):
        await mclient.request(method, "/api/v1/auth/me")
    body = (await mclient.get("/metrics", headers=bearer())).text
    series = [ln for ln in body.splitlines()
              if ln.startswith("shrt_http_request_duration_seconds_count")]
    routes = {ln.split('route="')[1].split('"')[0] for ln in series}
    methods = {ln.split('method="')[1].split('"')[0] for ln in series}
    assert "unmatched" in routes and not any("/random/" in r for r in routes)
    assert methods <= {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "OTHER"}
    assert "OTHER" in methods
    assert len(series) < 20


def test_status_class_and_method_helpers():
    assert metrics.status_class(204) == "2xx" and metrics.status_class(503) == "5xx"
    assert metrics.status_class(0) == "other" and metrics.status_class(700) == "other"
    assert metrics.bounded_method("GET") == "GET" and metrics.bounded_method("get") == "OTHER"


async def test_two_apps_do_not_collide_on_registration(tmp_path):
    """Per-app registries: building apps repeatedly in one process is fine."""
    for i in range(3):
        async with make_client(make_settings(tmp_path, f"{i}.db", metrics_token=TOKEN)) as c:
            assert (await c.get("/metrics", headers=bearer())).status_code == 200


# --- multiprocess ----------------------------------------------------------------------------------

CHILD = """
import sys
from app.metrics import Metrics
m = Metrics()
n = int(sys.argv[1])
for _ in range(n):
    m.redirects.labels("hit").inc()
m.click_batch.observe(n)
m.http_duration.labels("GET", "/{code}", "3xx").observe(0.01)
"""


def run_child(mp_dir: Path, n: int) -> None:
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(mp_dir), "PYTHONPATH": str(BACKEND)}
    subprocess.run([sys.executable, "-c", CHILD, str(n)], env=env, cwd=BACKEND, check=True)


def test_multiprocess_totals_merge_across_processes(tmp_path, monkeypatch):
    mp_dir = tmp_path / "prom"
    mp_dir.mkdir()
    run_child(mp_dir, 3)  # two separate OS processes: two sets of files, like 2 workers
    run_child(mp_dir, 4)
    assert len(list(mp_dir.glob("*.db"))) >= 2
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(mp_dir))
    text = metrics.render(CollectorRegistry()).decode()  # the registry is ignored here
    assert 'shrt_redirects_total{outcome="hit"} 7.0' in text
    assert "shrt_click_flush_batch_size_count 2.0" in text
    assert "shrt_click_flush_batch_size_sum 7.0" in text
    assert ('shrt_http_request_duration_seconds_count{method="GET",route="/{code}",'
            'status_class="3xx"} 2.0') in text


def test_stale_files_would_be_summed_which_is_why_the_dir_is_cleaned_at_start(
    tmp_path, monkeypatch
):
    mp_dir = tmp_path / "prom"
    mp_dir.mkdir()
    run_child(mp_dir, 5)  # "the previous container run"
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(mp_dir))
    assert 'shrt_redirects_total{outcome="hit"} 5.0' in metrics.render(CollectorRegistry()).decode()
    for f in mp_dir.glob("*.db"):  # what the container start script does
        f.unlink()
    assert "shrt_redirects_total{" not in metrics.render(CollectorRegistry()).decode()


def test_dockerfile_cleans_the_multiprocess_dir_before_the_server_starts():
    dockerfile = (BACKEND / "Dockerfile").read_text()
    assert "PROMETHEUS_MULTIPROC_DIR" in dockerfile
    cmd = dockerfile[dockerfile.index("\nCMD"):]
    assert cmd.index("rm -rf") < cmd.index("app.init_db") < cmd.index("uvicorn")
    assert "mkdir -p" in cmd
