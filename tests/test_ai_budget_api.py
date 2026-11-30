import json
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.agents.chat import TextDelta
from backend.db_models import UsageEvent, User
from backend.llm import Usage
from tests.conftest import TEST_CLERK_USER_ID


def _parse_sse(text: str) -> list[dict]:
    return [
        json.loads(chunk.replace("data: ", "")) for chunk in text.split("\n\n") if chunk.strip()
    ]


@pytest_asyncio.fixture
async def chapter(authed_client):
    client, project_id = authed_client
    doc_id = (
        await client.post(f"/projects/{project_id}/documents", json={"title": "Chapter 1"})
    ).json()["id"]
    return client, project_id, doc_id


@pytest_asyncio.fixture
async def user(db):
    return (
        await db.execute(select(User).where(User.clerk_user_id == TEST_CLERK_USER_ID))
    ).scalar_one()


async def _spend(db, user, dollars):
    db.add(
        UsageEvent(
            user_id=user.id,
            model_key="haiku",
            operation="draft",
            cost_micro_usd=int(dollars * 1_000_000),
        )
    )
    await db.commit()


@pytest.fixture(autouse=True)
def budget(monkeypatch):
    monkeypatch.setenv("MONTHLY_BUDGET_USD", "5.00")


# ---------------------------------------------------------------------------
# GET / PATCH /me
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_starts_on_haiku_with_an_untouched_budget(authed_client):
    client, _ = authed_client
    me = (await client.get("/me")).json()
    assert me["model_key"] == "haiku"
    assert me["usage"] == {
        "spent_usd": 0.0,
        "budget_usd": 5.0,
        "percent": 0.0,
        "blocked": False,
        "period_end": me["usage"]["period_end"],
    }


@pytest.mark.asyncio
async def test_me_serves_the_model_catalogue_for_the_picker(authed_client):
    client, _ = authed_client
    models = (await client.get("/me")).json()["models"]
    assert [m["key"] for m in models] == ["haiku", "sonnet", "opus"]
    assert all(m["label"] and m["hint"] for m in models)


@pytest.mark.asyncio
async def test_choosing_a_model_persists(authed_client):
    client, _ = authed_client
    resp = await client.patch("/me", json={"model_key": "opus"})
    assert resp.status_code == 200
    assert resp.json()["model_key"] == "opus"
    assert (await client.get("/me")).json()["model_key"] == "opus"


@pytest.mark.asyncio
async def test_an_unknown_model_is_refused(authed_client):
    client, _ = authed_client
    resp = await client.patch("/me", json={"model_key": "gpt-5"})
    assert resp.status_code == 422
    assert (await client.get("/me")).json()["model_key"] == "haiku"


@pytest.mark.asyncio
async def test_me_requires_auth(api_client):
    resp = await api_client.get("/me")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# The chosen model reaches the agents
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generation_runs_on_the_model_the_writer_picked(chapter, sample_scene_plan):
    client, project_id, doc_id = chapter
    await client.patch("/me", json={"model_key": "opus"})

    mock = AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": Usage()})
    with patch("backend.routes.generate.planner_node", new=mock):
        await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")
    assert mock.call_args.args[1] == "opus"


# ---------------------------------------------------------------------------
# Metering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_plan_records_what_it_cost(chapter, sample_scene_plan, db, user):
    client, project_id, doc_id = chapter
    await client.patch("/me", json={"model_key": "opus"})

    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    with patch(
        "backend.routes.generate.planner_node",
        new=AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": usage}),
    ):
        resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")

    event = (await db.execute(select(UsageEvent))).scalars().one()
    assert event.operation == "plan"
    assert event.model_key == "opus"
    assert event.cost_micro_usd == 30_000_000  # $5/MTok in + $25/MTok out
    # The response carries the fresh meter, so the editor updates without polling.
    assert resp.json()["usage"]["spent_usd"] == 30.0
    assert resp.json()["usage"]["blocked"] is True


async def _with_a_draft(client, project_id, doc_id):
    await client.patch(
        f"/projects/{project_id}/documents/{doc_id}",
        json={"body": "Elena raised her right hand."},
    )


def _review(on_call=None):
    """Patch a review pass with one that bills $1 and finds nothing."""

    def fake(reviewer, state, model_key, on_usage):
        async def events():
            if on_call:
                on_call(state)
            yield TextDelta("Nothing to report.")
            on_usage(Usage(input_tokens=1_000_000))

        return events()

    return patch("backend.routes.chat.reviewer_event_stream", new=fake)


@pytest.mark.asyncio
async def test_a_completed_review_reports_usage_in_its_done_frame(chapter):
    client, project_id, doc_id = chapter
    await _with_a_draft(client, project_id, doc_id)

    with _review():
        resp = await client.post(
            f"/projects/{project_id}/documents/{doc_id}/chat/stream", json={"agent": "continuity"}
        )
    done = next(f for f in _parse_sse(resp.text) if f["type"] == "done")
    assert done["usage"]["spent_usd"] == 1.0
    assert done["usage"]["percent"] == 20.0


@pytest.mark.asyncio
async def test_a_review_pass_is_metered_as_review(chapter, db):
    client, project_id, doc_id = chapter
    await _with_a_draft(client, project_id, doc_id)

    with _review():
        await client.post(
            f"/projects/{project_id}/documents/{doc_id}/chat/stream", json={"agent": "continuity"}
        )
    assert await _operations(db) == ["review"]


@pytest_asyncio.fixture
async def chapter_after_a_written_one(chapter, summaries_mode):
    """A chapter whose predecessor has a body but no summary yet, so any
    generation on it first refreshes that summary: a billed call.

    `summaries_mode` because the predecessor is one line long: a real project
    that short reads its chapters directly and summarizes nothing.
    """
    client, project_id, doc_id = chapter
    earlier = (
        await client.post(f"/projects/{project_id}/documents", json={"title": "Chapter 0"})
    ).json()["id"]
    await client.patch(
        f"/projects/{project_id}/documents/{earlier}", json={"body": "Elena left home."}
    )
    bible = (await client.get(f"/projects/{project_id}/documents")).json()[0]["id"]
    await client.put(
        f"/projects/{project_id}/documents/order",
        json={"document_ids": [bible, earlier, doc_id]},
    )
    return client, project_id, doc_id


def _billed_summary():
    return patch(
        "backend.context.summarize_node",
        new=AsyncMock(return_value=("Elena departed.", Usage(input_tokens=1_000_000))),
    )


async def _operations(db) -> list[str]:
    return sorted(e.operation for e in (await db.execute(select(UsageEvent))).scalars().all())


@pytest.mark.asyncio
async def test_summarizer_calls_are_metered_too(chapter_after_a_written_one, sample_scene_plan, db):
    """They fire implicitly before a generation; unmetered they would be spend
    the writer never sees."""
    client, project_id, doc_id = chapter_after_a_written_one

    with (
        _billed_summary(),
        patch(
            "backend.routes.generate.planner_node",
            new=AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": Usage()}),
        ),
    ):
        await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")

    assert await _operations(db) == ["plan", "summarize"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,agent", [("plan", "planner_node")])
async def test_summaries_stay_metered_when_the_generation_after_them_fails(
    chapter_after_a_written_one, db, path, agent
):
    client, project_id, doc_id = chapter_after_a_written_one

    with (
        _billed_summary(),
        patch(
            f"backend.routes.generate.{agent}",
            new=AsyncMock(side_effect=RuntimeError("model exploded")),
        ),
        pytest.raises(RuntimeError, match="model exploded"),
    ):
        await client.post(f"/projects/{project_id}/documents/{doc_id}/{path}")

    assert await _operations(db) == ["summarize"]


def _exploding_review(reviewer, state, model_key, on_usage):
    async def events():
        raise RuntimeError("model exploded")
        yield  # pragma: no cover — makes this an async generator

    return events()


@pytest.mark.asyncio
async def test_summaries_stay_metered_when_the_stream_after_them_fails(
    chapter_after_a_written_one, db
):
    client, project_id, doc_id = chapter_after_a_written_one
    await _with_a_draft(client, project_id, doc_id)

    with (
        _billed_summary(),
        patch("backend.routes.chat.reviewer_event_stream", new=_exploding_review),
    ):
        resp = await client.post(
            f"/projects/{project_id}/documents/{doc_id}/chat/stream", json={"agent": "continuity"}
        )

    assert (
        "model exploded" in next(f for f in _parse_sse(resp.text) if f["type"] == "error")["detail"]
    )
    assert await _operations(db) == ["summarize"]


# ---------------------------------------------------------------------------
# The budget gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,body",
    [
        ("plan", None),
        ("chat/stream", {"content": "Draft it."}),
        ("chat/stream", {"agent": "continuity"}),
        ("rewrite/stream", {"instruction": "tighten", "selection": "Some prose."}),
    ],
)
async def test_every_generation_route_refuses_once_the_budget_is_spent(
    chapter, db, user, path, body
):
    client, project_id, doc_id = chapter
    await _spend(db, user, 5.00)

    resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/{path}", json=body)
    assert resp.status_code == 402
    assert "used up" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_a_blocked_stream_fails_as_a_status_not_an_error_frame(chapter, db, user):
    """The gate runs before the StreamingResponse exists, so the client sees a
    plain 402 body rather than an error frame inside a 200."""
    client, project_id, doc_id = chapter
    await _spend(db, user, 5.00)

    resp = await client.post(
        f"/projects/{project_id}/documents/{doc_id}/chat/stream", json={"agent": "continuity"}
    )
    assert resp.status_code == 402
    assert "text/event-stream" not in resp.headers.get("content-type", "")


@pytest.mark.asyncio
async def test_disabling_the_budget_lets_an_overspent_writer_generate(
    chapter, sample_scene_plan, db, user, monkeypatch
):
    client, project_id, doc_id = chapter
    await _spend(db, user, 50.00)
    monkeypatch.setenv("DISABLE_AI_BUDGET", "true")

    with patch(
        "backend.routes.generate.planner_node",
        new=AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": Usage()}),
    ):
        resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")
    assert resp.status_code == 200
    assert (await client.get("/me")).json()["usage"]["blocked"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "0", "false", "no"])
async def test_only_an_explicit_true_disables_the_budget(chapter, db, user, monkeypatch, value):
    client, project_id, doc_id = chapter
    await _spend(db, user, 5.00)
    monkeypatch.setenv("DISABLE_AI_BUDGET", value)

    resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")
    assert resp.status_code == 402


@pytest.mark.asyncio
async def test_generation_still_runs_just_under_the_budget(chapter, sample_scene_plan, db, user):
    client, project_id, doc_id = chapter
    await _spend(db, user, 4.99)

    with patch(
        "backend.routes.generate.planner_node",
        new=AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": Usage()}),
    ):
        resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_a_per_user_override_lifts_the_cap(chapter, sample_scene_plan, db, user):
    client, project_id, doc_id = chapter
    await _spend(db, user, 5.00)
    user.monthly_budget_micro_usd = 20_000_000
    await db.commit()

    with patch(
        "backend.routes.generate.planner_node",
        new=AsyncMock(return_value={"scene_plan": sample_scene_plan, "usage": Usage()}),
    ):
        resp = await client.post(f"/projects/{project_id}/documents/{doc_id}/plan")
    assert resp.status_code == 200
    assert (await client.get("/me")).json()["usage"]["budget_usd"] == 20.0


# ---------------------------------------------------------------------------
# Requests fired at once
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def parallel_client(tmp_path, fake_clerk, fake_anthropic):
    """A client whose every request opens its own session on a file database,
    as in production, so requests can truly run side by side."""
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from backend.db import get_db
    from backend.db_models import Base
    from backend.main import app

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'parallel.db'}")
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
        yield client, f"/projects/{project_id}/documents/{doc_id}"
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,body",
    [
        ("plan", None),
        ("chat/stream", {"content": "Draft it."}),
        ("rewrite/stream", {"instruction": "tighten", "selection": "Some prose."}),
    ],
)
async def test_requests_fired_at_once_cannot_spend_past_the_budget(
    parallel_client, monkeypatch, path, body
):
    """Less than one call's cost: the first request may run, and every request
    started alongside it must see what it spent, streams included."""
    import asyncio

    client, chapter_url = parallel_client
    monkeypatch.setenv("MONTHLY_BUDGET_USD", "0.0001")

    responses = await asyncio.gather(
        *(client.post(f"{chapter_url}/{path}", json=body) for _ in range(6))
    )
    assert sorted(r.status_code for r in responses) == [200, 402, 402, 402, 402, 402]
