"""The /monitoring tunnel forwards the SPA's Sentry envelopes, and nothing else, to Sentry."""

import json

import httpx
import pytest

from backend.routes import monitoring

DSN = "https://publickey@o1.ingest.de.sentry.io/2"
INGEST_URL = "https://o1.ingest.de.sentry.io/api/2/envelope/"


def envelope(dsn: str = DSN) -> bytes:
    header = {"event_id": "9ec79c33ec9942ab8353589fcb2e04dc", "dsn": dsn}
    event = {"exception": {"values": [{"type": "Error", "value": "boom"}]}}
    return f'{json.dumps(header)}\n{{"type":"event"}}\n{json.dumps(event)}\n'.encode()


@pytest.fixture
def sentry(monkeypatch):
    """Sentry's ingest, stubbed at the HTTP layer. Holds every request it received."""
    monkeypatch.setenv("VITE_SENTRY_DSN", DSN)
    received: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(429, headers={"X-Sentry-Rate-Limits": "60::organization"})

    monkeypatch.setattr(
        monitoring, "client", httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    return received


async def test_an_envelope_for_the_spas_dsn_is_forwarded_unchanged(api_client, sentry):
    body = envelope()
    r = await api_client.post("/monitoring", content=body)

    [forwarded] = sentry
    assert str(forwarded.url) == INGEST_URL
    assert forwarded.content == body
    assert forwarded.headers["content-type"] == "application/x-sentry-envelope"
    # Sentry's answer, rate limits included, reaches the browser SDK so it backs off.
    assert r.status_code == 429
    assert r.headers["x-sentry-rate-limits"] == "60::organization"


@pytest.mark.parametrize(
    "dsn",
    [
        "https://otherkey@o1.ingest.de.sentry.io/2",
        "https://publickey@o1.ingest.de.sentry.io/3",
        "https://publickey@evil.example/2",
        "http://publickey@o1.ingest.de.sentry.io/2",
    ],
)
async def test_an_envelope_for_another_project_is_refused_and_not_forwarded(
    api_client, sentry, dsn
):
    r = await api_client.post("/monitoring", content=envelope(dsn))
    assert r.status_code == 403
    assert sentry == []


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json\n{}",
        b'{"event_id": "1"}\n{}',
        b"[1]\n{}",
        b'{"dsn": "nonsense"}\n{}',
        # Nested past the JSON parser's recursion limit.
        b"[" * 100_000 + b"\n{}",
    ],
)
async def test_a_body_that_is_not_an_envelope_is_refused(api_client, sentry, body):
    r = await api_client.post("/monitoring", content=body)
    assert r.status_code == 400
    assert sentry == []


async def test_an_oversize_body_is_refused_by_its_declared_length_before_it_is_read(
    api_client, sentry
):
    # Only the declared length is too big, so the check that refuses it never read the body.
    length = str(monitoring.MAX_ENVELOPE_BYTES + 1)
    r = await api_client.post("/monitoring", content=envelope(), headers={"Content-Length": length})
    assert r.status_code == 413
    assert sentry == []


async def test_an_oversize_body_without_a_length_is_refused(api_client, sentry):
    async def chunks():
        yield envelope()
        for _ in range(2):
            yield b"x" * monitoring.MAX_ENVELOPE_BYTES

    # A streamed body is sent chunked, with no Content-Length to check up front.
    r = await api_client.post("/monitoring", content=chunks())
    assert r.status_code == 413
    assert sentry == []


async def test_the_tunnel_is_off_without_the_spas_dsn(api_client, sentry, monkeypatch):
    monkeypatch.delenv("VITE_SENTRY_DSN")
    r = await api_client.post("/monitoring", content=envelope())
    assert r.status_code == 404
    assert sentry == []


async def test_an_unreachable_sentry_is_a_bad_gateway(api_client, monkeypatch):
    monkeypatch.setenv("VITE_SENTRY_DSN", DSN)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    transport = httpx.MockTransport(unreachable)
    monkeypatch.setattr(monitoring, "client", httpx.AsyncClient(transport=transport))
    r = await api_client.post("/monitoring", content=envelope())
    assert r.status_code == 502
