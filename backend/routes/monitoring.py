import json
import logging

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from sentry_sdk.utils import BadDsn, Dsn

from backend.settings import get_browser_sentry_dsn

_logger = logging.getLogger(__name__)

router = APIRouter()

MAX_ENVELOPE_BYTES = 1024 * 1024

# Shared so envelopes reuse one connection to Sentry; tests swap it for a stub.
client = httpx.AsyncClient(timeout=5.0)

# Sentry's rate limits, which the browser SDK obeys to back off.
_PASSED_HEADERS = ("retry-after", "x-sentry-rate-limits")


def _identity(dsn: Dsn) -> tuple[str, str, str, str, str]:
    return (dsn.scheme, dsn.netloc, dsn.path, dsn.public_key, dsn.project_id)


async def _read_capped(request: Request) -> bytes:
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        raise HTTPException(status_code=400) from None
    if declared > MAX_ENVELOPE_BYTES:
        raise HTTPException(status_code=413)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_ENVELOPE_BYTES:
            raise HTTPException(status_code=413)
    return bytes(body)


# Unauthenticated on purpose, like /billing/webhook: errors on signed-out pages and expired sessions must reach Sentry.
@router.post("/monitoring")
async def tunnel(request: Request) -> Response:
    """Forward the SPA's Sentry envelopes, which ad blockers stop on their way to Sentry's host.

    Only envelopes for the SPA's own DSN go through, and only to that DSN's project,
    so the route cannot relay anything anywhere else.
    """
    allowed = get_browser_sentry_dsn()
    if allowed is None:
        raise HTTPException(status_code=404)
    body = await _read_capped(request)
    end = body.find(b"\n")
    try:
        header = json.loads(body if end < 0 else body[:end])
        dsn = Dsn(header["dsn"])
    # RecursionError: a deeply nested header, which would otherwise be a 500 reported to the backend's Sentry.
    except (ValueError, TypeError, KeyError, BadDsn, RecursionError):
        raise HTTPException(status_code=400, detail="Not a Sentry envelope for this app.")
    if _identity(dsn) != _identity(allowed):
        raise HTTPException(status_code=403, detail="Envelope is for another Sentry project.")
    try:
        upstream = await client.post(
            allowed.to_auth().get_api_url(),
            content=body,
            headers={"Content-Type": "application/x-sentry-envelope"},
        )
    except httpx.HTTPError as e:
        # Not raised: the backend's own Sentry would report it, and an outage would flood it.
        _logger.warning("Sentry tunnel could not reach Sentry: %r", e)
        return Response(status_code=502)
    passed = {k: v for k, v in upstream.headers.items() if k in _PASSED_HEADERS}
    return Response(status_code=upstream.status_code, headers=passed)
