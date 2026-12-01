"""A writer who closes the tab mid-reply has still used the tokens written so
far. The client is driven at the ASGI boundary, as uvicorn drives the app, and
hangs up at a chosen moment. The ledger is read as soon as the app returns: the
usage must be written within the request, not whenever the garbage collector
gets to an abandoned stream."""

import asyncio
import contextlib
import gc
import json
from collections.abc import Awaitable, Callable

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import ClientDisconnect

from backend.db import get_db
from backend.db_models import Base, UsageEvent
from backend.llm import billable_token_estimate
from backend.main import app
from tests.conftest import TEST_CLERK_USER_ID
from tests.fake_anthropic import Reply

# Some tests cancel a query mid-flight on purpose, which strands its aiosqlite
# connection until the collector reclaims it, sometimes one test later.
pytestmark = pytest.mark.filterwarnings(
    "ignore:The garbage collector is trying to clean up non-checked-in connection"
)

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
    gone_before_body: bool = False,
) -> None:
    """Send one request straight to the app, and hang up once `hang_up_when`
    returns; or, with `gone_before_body`, be gone by the time the response
    starts, as an ASGI 2.4 server reports with an OSError from `send`."""
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        await hang_up_when()
        return {"type": "http.disconnect"}

    async def send(message):
        if gone_before_body and message["type"] == "http.response.start":
            raise OSError("client disconnected")
        if on_chunk and message["type"] == "http.response.body" and message.get("body"):
            await on_chunk()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4" if gone_before_body else "2.3"},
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
    # Reclaim any connection a test stranded while this module's warning
    # filter applies, not in whichever later test the collector next runs.
    gc.collect()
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
    assert row.output_tokens == billable_token_estimate("Once upon ")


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
    assert row.output_tokens >= billable_token_estimate("Once ")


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
    assert row.input_tokens >= billable_token_estimate(json.dumps(request["messages"]))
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
    close = AsyncSession.close

    async def close_after_a_cancelled_query(session):
        try:
            await close(session)
        except (OperationalError, ValueError):  # aiosqlite: "Connection closed"
            await session.invalidate()  # drop the broken connection rather than leak it

    monkeypatch.setattr(AsyncSession, "close", close_after_a_cancelled_query)
    await _request(f"{url}/{path}", body, hang_up_when=committed.wait)

    assert [(r.operation, r.input_tokens) for r in await _ledger(sessions)] == [(operation, 900)]


@STREAMS
async def test_a_stream_abandoned_before_its_response_headers_is_metered(
    chapter_url, fake_anthropic, path, body, operation
):
    """Cancelled while the call waits for its response headers: the request
    was sent, so its input is estimated."""
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(hang_before_headers=True))

    await _request(f"{url}/{path}", body, hang_up_when=fake_anthropic.hanging.wait)

    [row] = await _ledger(sessions)
    assert row.operation == operation
    assert row.input_tokens >= billable_token_estimate(
        json.dumps(fake_anthropic.calls[0]["messages"])
    )
    assert row.output_tokens == 0


async def test_a_correction_abandoned_before_its_headers_is_metered_too(
    chapter_url, fake_anthropic
):
    """The first call's fix does not apply, so the turn asks again; the
    writer leaves while that second call is still waiting."""
    url, sessions = chapter_url
    bad_fix = {"fixes": [{"find": "Not in the chapter.", "replace": "x", "explanation": "."}]}
    fake_anthropic.reply(
        Reply(tool=("suggest_fixes", bad_fix), stop_reason="tool_use", input_tokens=900),
        Reply(hang_before_headers=True),
    )

    await _request(
        f"{url}/chat/stream", {"content": "Fix it."}, hang_up_when=fake_anthropic.hanging.wait
    )

    rows = await _ledger(sessions)
    assert len(fake_anthropic.calls) == 2
    assert [r.operation for r in rows] == ["chat", "chat"]
    exact, estimated = sorted(rows, key=lambda r: r.input_tokens != 900)
    assert exact.input_tokens == 900
    assert estimated.input_tokens >= billable_token_estimate(
        json.dumps(fake_anthropic.calls[1]["messages"])
    )


async def test_a_refused_call_is_not_metered(chapter_url, fake_anthropic):
    """The API answered with an error before streaming anything: nothing was billed."""
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(error_status=529))

    await _request(f"{url}/rewrite/stream", REWRITE[1], hang_up_when=asyncio.Event().wait)

    assert await _ledger(sessions) == []


async def test_usage_collected_before_the_stream_is_metered_when_the_client_is_gone(
    chapter_url, fake_anthropic, summaries_mode
):
    """A stale earlier chapter is summarized before the reply starts. The
    client is gone before the body is read, so the reply never runs; the
    summary it paid for is still written."""
    url, sessions = chapter_url
    project_url = url.rsplit("/documents/", 1)[0]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = f"Bearer {TEST_CLERK_USER_ID}"
        later = (await client.post(f"{project_url}/documents", json={})).json()["id"]
    fake_anthropic.reply(Reply(text=["Earlier, Elena left."], input_tokens=300))

    with contextlib.suppress(ClientDisconnect):
        await _request(
            f"{project_url}/documents/{later}/chat/stream",
            {"content": "Draft it."},
            hang_up_when=asyncio.Event().wait,
            gone_before_body=True,
        )

    assert len(fake_anthropic.calls) == 1  # the summary; the reply never started
    assert [(r.operation, r.input_tokens) for r in await _ledger(sessions)] == [("summarize", 300)]


async def test_a_usage_commit_that_never_returns_cannot_pin_the_stream(
    chapter_url, fake_anthropic, monkeypatch
):
    """Every write of the usage is bounded: the request ends with an error
    rather than holding its task, and the writer's AI lock, forever."""
    url, _ = chapter_url
    monkeypatch.setattr("backend.routes.sse.CLEANUP_SECONDS", 0.05)
    commit = AsyncSession.commit
    released = asyncio.Event()

    async def hangs_on_usage(session):
        if any(isinstance(o, UsageEvent) for o in session.new):
            await released.wait()
        await commit(session)

    monkeypatch.setattr(AsyncSession, "commit", hangs_on_usage)

    async def request():
        with contextlib.suppress(TimeoutError):  # the bounded write giving up
            await _request(f"{url}/rewrite/stream", REWRITE[1], hang_up_when=asyncio.Event().wait)

    task = asyncio.ensure_future(request())
    done, _ = await asyncio.wait({task}, timeout=2)
    released.set()  # a shielded write ignores cancellation, so let it finish to end the test
    await task
    assert done, "the stream was still writing its usage after 2 seconds"


async def test_a_usage_commit_that_lands_but_never_returns_is_written_once(
    chapter_url, fake_anthropic, monkeypatch
):
    """The commit reaches the database and then hangs past the deadline. It may
    have landed, so neither the retry nor the cleanup may write the rows again."""
    url, sessions = chapter_url
    fake_anthropic.reply(Reply(text=["Once ", "upon"], input_tokens=900))
    monkeypatch.setattr("backend.routes.sse.CLEANUP_SECONDS", 0.05)
    commit = AsyncSession.commit

    async def lands_then_hangs(session):
        writes_usage = any(isinstance(o, UsageEvent) for o in session.new)
        await commit(session)
        if writes_usage:
            await asyncio.Event().wait()

    monkeypatch.setattr(AsyncSession, "commit", lands_then_hangs)
    with contextlib.suppress(TimeoutError):  # the bounded write giving up
        await _request(f"{url}/rewrite/stream", REWRITE[1], hang_up_when=asyncio.Event().wait)
    monkeypatch.undo()

    assert [(r.operation, r.input_tokens) for r in await _ledger(sessions)] == [("rewrite", 900)]


def test_the_output_estimate_errs_high_for_every_script():
    assert billable_token_estimate("Once upon") == 3
    # About one token a character in Chinese or Japanese; three a token would bill a third.
    assert billable_token_estimate("昔々、ある所に") == 7
