FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
RUN useradd -r app && chown -R app /app
USER app
# Prometheus multiprocess mode (see app/metrics.py): every uvicorn worker writes its own
# counter files here and /metrics sums them. Must be set before the app is imported.
ENV AUTO_CREATE_TABLES=false WORKERS=4 PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
# The first command empties the metrics directory: files left over from a previous run of
# this container (docker restart keeps /tmp) would be summed into the new counters.
CMD ["sh", "-c", "rm -rf \"$PROMETHEUS_MULTIPROC_DIR\" && mkdir -p \"$PROMETHEUS_MULTIPROC_DIR\" && python -m app.init_db && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers $WORKERS --proxy-headers --forwarded-allow-ips='*' --no-access-log"]
