"""A writer who closes the tab mid-reply has still used the tokens written so
far. The client is driven at the ASGI boundary, as uvicorn drives the app, and
hangs up at a chosen moment. The ledger is read as soon as the app returns: the
usage must be written within the request, not whenever the garbage collector
gets to an abandoned stream."""

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.db import get_db
from backend.db_models import Base, UsageEvent
from backend.llm import estimate_tokens
from backend.main import app
from tests.conftest import TEST_CLERK_USER_ID
from tests.fake_anthropic import Reply

CHAT = ("chat/stream", {"content": "Draft it."}, "chat")
REVIEW = ("chat/stream", {"agent": "continuity"}, "review")
REWRITE = ("rewrite/stream", {"instruction": "tighten", "selection": "Some prose."}, "rewrite")
STREAMS = pytest.mark.parametrize(
    "path,body,operation", [CHAT, REVIEW, REWRITE], ids=["chat", "review", "rewrite"]
)


async def _request(
    path: str,
    body: dict,
    *,
    hang_up_when: Callable[[], Awaitable[object]],
    on_chunk: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Send one request straight to the app, and hang up once `hang_up_when` returns."""
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        await hang_up_when()
        return {"type": "http.disconnect"}

    async def send(message):
        if on_chunk and message["type"] == "http.response.body" and message.get("body"):
            await on_chunk()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "server": ("test", 80),
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"authorization", f"Bearer {TEST_CLERK_USER_ID}".encode()),
        ],
    }
    await app(scope, receive, send)


@pytest_asyncio.fixture
async def chapter_url(tmp_path, fake_clerk, fake_anthropic):
    """A chapter with a body, on a file database with one session per request,
    as in production: an abandoned stream's usage goes through its own session."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'maya.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def per_request():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = per_request
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = f"Bearer {TEST_CLERK_USER_ID}"
        project_id = (await client.post("/projects", json={"name": "N"})).json()["project_id"]
        doc_id = (await client.post(f"/projects/{project_id}/documents", json={})).json()["id"]
        url = f"/projects/{project_id}/documents/{doc_id}"
        await client.patch(url, json={"body": "Some prose."})
    yield url, sessions
    app.dependency_overrides.clear()
    await engine.dispose()


async def _ledger(sessions) -> list[UsageEvent]:
    async with sessions() as session:
        return list((await session.execute(select(UsageEvent))).scalars())


@STREAMS
async def test_a_stream_abandoned_while_the_model_writes_is_metered(
    chapter_url, fake_anthropic, path, body, operation
):
    url, sessions = chapter_url
    # message_start, the text block's start, and two deltas; then the model goes quiet.
    fake_anthropic.reply(Reply(text=["Once ", "upon ", "a time"], input_tokens=900, hang_after=4))

    await _request(f"{url}/{path}", body, hang_up_when=fake_anthropic.hanging.wait)

    [row] = await _ledger(sessions)
    assert (row.operation, row.input_tokens) == (operation, 900)
    assert row.output_tokens == estimate_tokens("Once upon ")


@STREAMS
async def test_a_stream_abandoned_while_a_chunk_is_sent_is_metered(
    chapter_url, fake_anthropic, path, body, operation
):
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(text=["Once ", "upon ", "a time"], input_tokens=900))
    hung_up = asyncio.Event()

    async def hang_up_mid_send():
        hung_up.set()
        await asyncio.sleep(0)  # the hang-up lands while this chunk is still being sent

    await _request(f"{url}/{path}", body, hang_up_when=hung_up.wait, on_chunk=hang_up_mid_send)

    [row] = await _ledger(sessions)
    assert (row.operation, row.input_tokens) == (operation, 900)
    assert row.output_tokens >= estimate_tokens("Once ")


@STREAMS
async def test_a_stream_abandoned_before_the_model_starts_is_metered(
    chapter_url, fake_anthropic, path, body, operation
):
    """No message_start yet, so nothing exact is known: the request is
    estimated, since it was sent and may already be billed."""
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(text=["Once "], hang_after=0))

    await _request(f"{url}/{path}", body, hang_up_when=fake_anthropic.hanging.wait)

    [row] = await _ledger(sessions)
    request = fake_anthropic.calls[0]
    assert row.operation == operation
    assert row.input_tokens >= estimate_tokens(json.dumps(request["messages"]))
    assert row.output_tokens == 0


@pytest.mark.parametrize("path,body,operation", [CHAT, REWRITE], ids=["chat", "rewrite"])
async def test_a_hang_up_as_the_usage_commits_writes_it_once(
    chapter_url, fake_anthropic, monkeypatch, path, body, operation
):
    """The commit reaches the database, and the hang-up lands before it
    returns. Cancelled there, the write would be rolled back in the session but
    not in the database, and the cleanup would write the same rows again."""
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(text=["Once ", "upon ", "a time"], input_tokens=900))
    committed = asyncio.Event()
    commit = AsyncSession.commit

    async def slow_to_return(session):
        writes_usage = any(isinstance(o, UsageEvent) for o in session.new)
        await commit(session)
        if writes_usage and not committed.is_set():
            committed.set()
            await asyncio.sleep(0.05)

    monkeypatch.setattr(AsyncSession, "commit", slow_to_return)

    # The hang-up then lands mid-query, after which aiosqlite cannot close the
    # request's session; the usage goes through a session of its own.
    with contextlib.suppress(OperationalError):
        await _request(f"{url}/{path}", body, hang_up_when=committed.wait)

    assert [(r.operation, r.input_tokens) for r in await _ledger(sessions)] == [(operation, 900)]


def test_the_output_estimate_errs_high_for_every_script():
    assert estimate_tokens("Once upon") == 3
    # About one token a character in Chinese or Japanese; three a token would bill a third.
    assert estimate_tokens("昔々、ある所に") == 7
