"""Public abuse reports (`POST /api/v1/reports`).

FOUNDATION STUB, owned by agent D. Public: no session and no CSRF header. Contract: always
202 with an identical body for every well-formed request (stored, deduplicated, dropped or
about an unknown link), 422 only for schema errors, 429 from `ctx.report_limiter` (charged on
every call). Never store a raw IP: use `crypto.hmac_hex(secret_key, "report-ip-v1", bucket)`.
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])
