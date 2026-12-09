"""Prometheus metrics (M8 E). Imported lazily, and only when METRICS_TOKEN is set.

Counters and histograms only. A gauge does not aggregate across the 4 uvicorn workers
unless a `multiprocess_mode` is chosen (and "live" modes need dead-worker cleanup), while a
sum of per-worker counters is exactly what we want. Rates, ratios and quantiles are PromQL
(`rate()`, `histogram_quantile()`), so nothing here needs to be a gauge.

Multiprocess mode: `prometheus_client` picks its value class (in-memory vs an mmap file per
process) when it is first imported, from the env var PROMETHEUS_MULTIPROC_DIR. So that
variable must exist BEFORE this module is imported: the Dockerfile sets it, and the
container start script empties the directory (stale `.db` files from the previous run would
otherwise be summed in). Each worker then writes its own files, and /metrics reads them all.

Label values are bounded: route TEMPLATES (never raw paths), fixed enums, method clamped to
the known set. A label fed from user input would let a client create unbounded series.
"""

import os

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client import multiprocess as _multiprocess
from prometheus_client.exposition import CONTENT_TYPE_LATEST

__all__ = ["CONTENT_TYPE_LATEST", "Metrics", "bounded_method", "render", "status_class"]

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})

# Seconds: a redirect is a few ms, an Argon2 login ~100 ms, a bulk create can take seconds.
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
BATCH_BUCKETS = (1, 5, 10, 50, 100, 500, 1000, 5000)
LAG_BUCKETS = (0.1, 0.5, 1, 2, 5, 10, 30, 60, 300)


def bounded_method(method: str) -> str:
    return method if method in _METHODS else "OTHER"


def status_class(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status < 600 else "other"


class Metrics:
    """All metric objects, registered on ONE registry. `create_app` builds one per app with
    its own registry, so tests that create many apps never hit "duplicate timeseries"."""

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        self.registry = registry if registry is not None else CollectorRegistry()
        r = self.registry
        self.http_duration = Histogram(
            "shrt_http_request_duration_seconds",
            "Request duration by route template.",
            ["method", "route", "status_class"], buckets=DURATION_BUCKETS, registry=r,
        )
        self.redirects = Counter(
            "shrt_redirects_total",
            "Redirect requests by outcome: hit, miss, 404, 410, 403, unlock.",
            ["outcome"], registry=r,
        )
        # hit ratio = rate(hit) / rate(hit + miss), a PromQL expression
        self.cache_lookups = Counter(
            "shrt_cache_lookups_total",
            "Redirect cache lookups (hit: cache answered, miss: fell back to the DB).",
            ["result"], registry=r,
        )
        self.click_batch = Histogram(
            "shrt_click_flush_batch_size", "Click events written per flush.",
            buckets=BATCH_BUCKETS, registry=r,
        )
        self.click_lag = Histogram(
            "shrt_click_flush_lag_seconds",
            "Age of the oldest click in a flushed batch (buffered mode lag).",
            buckets=LAG_BUCKETS, registry=r,
        )
        self.threat_scan = Counter(
            "shrt_threat_scan_total",
            "Threat rescan results: runs, partial, scanned, flagged, unflagged, errors.",
            ["result"], registry=r,
        )
        self.email_failures = Counter(
            "shrt_email_send_failures_total", "Emails that failed to send.", ["kind"],
            registry=r,
        )
        self.rate_limited = Counter(
            "shrt_rate_limit_rejections_total", "Requests rejected by a rate limiter.",
            ["limiter"], registry=r,
        )


def render(own: CollectorRegistry) -> bytes:
    """The /metrics body. With PROMETHEUS_MULTIPROC_DIR set (Docker), merge every worker's
    files into a throwaway registry; otherwise (dev, tests, single process) read `own`."""
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        merged = CollectorRegistry()
        _multiprocess.MultiProcessCollector(merged)
        return generate_latest(merged)
    return generate_latest(own)
