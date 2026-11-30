"""A writer who closes the tab mid-reply has still used the tokens written so
far. The client is driven at the ASGI boundary, as uvicorn drives the app, and
hangs up after the first chunk of the reply."""

import asyncio
import gc
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.db import get_db
from backend.db_models import Base, UsageEvent
from backend.main import app
from tests.conftest import TEST_CLERK_USER_ID
from tests.fake_anthropic import Reply


async def _hang_up_after_first_chunk(app, path: str, body: dict, *, model_hangs: bool) -> None:
    hung_up = asyncio.Event()
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        await hung_up.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            hung_up.set()
            if not model_hangs:
                # Let the hang-up land while this chunk is still being sent.
                await asyncio.sleep(0)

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
async def sessions(tmp_path, fake_clerk):
    """One session per request on a file database, as in production: the usage
    of a stream closed late is written on its own request's session."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'maya.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def per_request():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = per_request
    yield factory
    app.dependency_overrides.clear()
    await engine.dispose()


async def _usage_rows(sessions) -> list[UsageEvent]:
    """The ledger, once it has a row. Hung up while a chunk was being sent, the
    stream is left at a yield, and is closed, and its usage written, only once
    it is garbage-collected."""
    for _ in range(200):
        async with sessions() as session:
            rows = list((await session.execute(select(UsageEvent))).scalars())
        if rows:
            return rows
        gc.collect()
        await asyncio.sleep(0)
    return []


@pytest.mark.asyncio
@pytest.mark.parametrize("model_hangs", [True, False], ids=["while-writing", "while-sending"])
@pytest.mark.parametrize(
    "path,body,operation",
    [
        ("chat/stream", {"content": "Draft it."}, "chat"),
        ("chat/stream", {"agent": "continuity"}, "review"),
        ("rewrite/stream", {"instruction": "tighten", "selection": "Some prose."}, "rewrite"),
    ],
)
async def test_an_abandoned_stream_is_still_metered(
    sessions, fake_anthropic, path, body, operation, model_hangs
):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.headers["Authorization"] = f"Bearer {TEST_CLERK_USER_ID}"
        project_id = (await client.post("/projects", json={"name": "N"})).json()["project_id"]
        doc_id = (await client.post(f"/projects/{project_id}/documents", json={})).json()["id"]
        await client.patch(
            f"/projects/{project_id}/documents/{doc_id}", json={"body": "Some prose."}
        )
    fake_anthropic.reply(
        Reply(
            text=["Once ", "upon ", "a time"],
            input_tokens=900,
            hang_after=4 if model_hangs else None,
        )
    )

    await _hang_up_after_first_chunk(
        app, f"/projects/{project_id}/documents/{doc_id}/{path}", body, model_hangs=model_hangs
    )

    rows = await _usage_rows(sessions)
    assert [r.operation for r in rows] == [operation]
    assert rows[0].input_tokens == 900
    assert rows[0].output_tokens > 0
