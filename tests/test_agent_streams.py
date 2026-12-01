"""The agent routes end to end, with only Anthropic's HTTP API faked.

The route tests elsewhere replace the agent function, and the agent tests
replace the SDK's stream with hand-built events. These run the route, the agent
and the SDK's own parsing together over the wire format the API sends, which is
where a renamed SDK event or a dropped usage field would otherwise slip through.
"""

import json

import pytest
import pytest_asyncio
from sqlalchemy import select

from backend.db_models import UsageEvent
from tests.fake_anthropic import DEFAULT_PLAN, Reply

BODY = "Elena stood at the gates."


def _frames(resp) -> list[dict]:
    return [json.loads(f.removeprefix("data: ")) for f in resp.text.split("\n\n") if f]


async def _usage(db) -> list[tuple[str, int, int]]:
    rows = (await db.execute(select(UsageEvent).order_by(UsageEvent.created_at))).scalars()
    return [(e.operation, e.input_tokens, e.output_tokens) for e in rows]


@pytest_asyncio.fixture
async def chapter(authed_client, fake_anthropic):
    """(client, fake, chapter url) for a first chapter with a body."""
    client, project_id = authed_client
    doc_id = (
        await client.post(f"/projects/{project_id}/documents", json={"title": "Chapter 1"})
    ).json()["id"]
    url = f"/projects/{project_id}/documents/{doc_id}"
    await client.patch(url, json={"body": BODY})
    return client, fake_anthropic, url


CHAT = ("chat/stream", {"content": "Tighten it."}, "chat")
REVIEW = ("chat/stream", {"agent": "continuity"}, "review")
REWRITE = ("rewrite/stream", {"instruction": "tighten", "selection": "stood"}, "rewrite")


async def test_a_chat_reply_streams_and_is_stored_with_what_it_cost(chapter, db):
    client, fake, url = chapter
    fake.reply(Reply(text=["The gates ", "hold."], input_tokens=1200, output_tokens=40))

    frames = _frames(await client.post(f"{url}/chat/stream", json={"content": "Thoughts?"}))

    assert [f["text"] for f in frames if f["type"] == "delta"] == ["The gates ", "hold."]
    done = frames[-1]
    assert done["type"] == "done"
    assert [(m["role"], m["content"]) for m in done["messages"]] == [
        ("user", "Thoughts?"),
        ("assistant", "The gates hold."),
    ]
    assert done["usage"]["spent_usd"] > 0
    assert await _usage(db) == [("chat", 1200, 40)]


async def test_a_draft_streams_its_prose_as_it_is_written(chapter):
    client, fake, url = chapter
    draft = "Night fell on the Citadel, and the gates stayed shut."
    fake.reply(Reply(tool=("write_draft", {"mode": "replace", "text": draft})))

    frames = _frames(await client.post(f"{url}/chat/stream", json={"content": "Redraft it."}))

    progress = [f["text"] for f in frames if f["type"] == "proposal_progress"]
    assert len(progress) > 1, "the prose arrived in one lump"
    assert progress[-1] == draft
    assert all(draft.startswith(p) for p in progress)
    proposal = frames[-1]["messages"][1]["proposal"]
    assert (proposal["kind"], proposal["proposed_body"]) == ("write", draft)


async def test_a_review_pass_returns_its_fixes_as_one_reviewable_set(chapter, db):
    client, fake, url = chapter
    fix = {"find": "stood", "replace": "waited", "explanation": "Static verb.", "severity": "style"}
    fake.reply(Reply(text=["One slip."], tool=("suggest_fixes", {"fixes": [fix]})))

    frames = _frames(await client.post(f"{url}/chat/stream", json={"agent": "continuity"}))

    assert [t["name"] for t in fake.calls[0]["tools"]] == ["suggest_fixes"]
    reply = frames[-1]["messages"][1]
    assert reply["agent"] == "continuity"
    assert reply["proposal"]["kind"] == "suggestions"
    assert [(s["find"], s["replace"]) for s in reply["proposal"]["suggestions"]] == [
        ("stood", "waited")
    ]
    assert [op for op, *_ in await _usage(db)] == ["review"]


@pytest.mark.parametrize(
    "path,body,operation", [CHAT, REVIEW, REWRITE], ids=["chat", "review", "rewrite"]
)
async def test_an_api_error_mid_stream_ends_in_an_error_frame_and_changes_nothing(
    chapter, db, path, body, operation
):
    client, fake, url = chapter
    # Three events in: message_start, the text block's start, and one delta.
    fake.reply(Reply(text=["The gates ", "hold."], input_tokens=700, fail_after=3))

    frames = _frames(await client.post(f"{url}/{path}", json=body))

    assert [f["type"] for f in frames] == ["delta", "error"]
    assert "overloaded" in frames[-1]["detail"]
    # The call failed, but what it had read and written was billed.
    assert [(op, i) for op, i, _ in await _usage(db)] == [(operation, 700)]
    assert (await client.get(f"{url}/chat")).json()["messages"] == []
    assert (await client.get(url)).json()["body"] == BODY
    # Nothing was left half-done: the next turn goes through.
    assert (
        _frames(await client.post(f"{url}/chat/stream", json={"content": "Again."}))[-1]["type"]
        == "done"
    )


@pytest.mark.parametrize(
    "path,body,operation", [CHAT, REVIEW, REWRITE], ids=["chat", "review", "rewrite"]
)
async def test_a_reply_cut_off_at_max_tokens_is_an_error_but_still_billed(
    chapter, db, path, body, operation
):
    """Half a passage spliced over the writer's prose would delete the rest of
    it, so a truncated reply is refused; the call was billed all the same."""
    client, fake, url = chapter
    fake.reply(Reply(text=["She waited and then"], stop_reason="max_tokens", output_tokens=4096))

    frames = _frames(await client.post(f"{url}/{path}", json=body))

    assert [f["type"] for f in frames] == ["delta", "error"]
    assert "cut off" in frames[-1]["detail"]
    assert await _usage(db) == [(operation, 100, 4096)]
    assert (await client.get(f"{url}/chat")).json()["messages"] == []
    assert (await client.get(url)).json()["body"] == BODY


async def test_a_plan_is_read_off_the_forced_tool_call_and_stored(chapter, db):
    client, fake, url = chapter

    resp = await client.post(f"{url}/plan")

    assert fake.calls[0]["tool_choice"] == {"type": "tool", "name": "create_scene_plan"}
    assert resp.json()["plan"] == DEFAULT_PLAN
    assert (await client.get(url)).json()["plan"] == DEFAULT_PLAN
    assert [op for op, *_ in await _usage(db)] == ["plan"]


async def test_a_summary_is_read_off_the_reply_and_stored(chapter, db):
    client, fake, url = chapter
    fake.reply(Reply(text=["Elena arrives at the Citadel."], input_tokens=300, output_tokens=12))

    resp = await client.post(f"{url}/summary")

    assert resp.json()["summary"] == "Elena arrives at the Citadel."
    assert resp.json()["summary_status"] == "current"
    assert await _usage(db) == [("summarize", 300, 12)]
