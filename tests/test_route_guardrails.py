"""Invariants every route keeps, checked against every route the app serves.

A route added without a session check, an ownership check, or the budget gate
fails here by name. So does a route added without an entry in CALLS, which is
what keeps the checks below from quietly skipping it.
"""

import json
import re
import uuid
from dataclasses import dataclass

import pytest
import pytest_asyncio
from fastapi.routing import RouteContext, iter_route_contexts
from sqlalchemy import func, select

from backend import billing, chat_storage
from backend.db_models import UsageEvent, User
from backend.routes.deps import require_project
from backend.usage import require_ai_budget
from tests.fake_anthropic import client_modules, modules_constructing_a_client

#: Routes that serve no writer's data, so they take no session. Keep this short.
PUBLIC = {
    ("GET", "/health"),  # the platform's liveness probe
    ("GET", "/"),  # the SPA shell, which signs in client-side
    ("GET", "/{full_path:path}"),  # the same shell, on a hard reload of a client route
    # FastAPI's schema and docs pages describe the API and hold no data.
    ("GET", "/openapi.json"),
    ("GET", "/docs"),
    ("GET", "/docs/oauth2-redirect"),
    ("GET", "/redoc"),
    # Stripe calls this, not a writer. It has no session and is authenticated
    # by the signature of its body against STRIPE_WEBHOOK_SECRET instead.
    ("POST", "/billing/webhook"),
    # The SPA's Sentry tunnel, which must work signed out. It forwards only
    # envelopes for VITE_SENTRY_DSN, and only to that project.
    ("POST", "/monitoring"),
}

P = "/projects/{project_id}"
D = P + "/documents/{document_id}"

#: How a writer's client calls each authenticated route: its JSON body, or a
#: function of the seeded story that returns one.
CALLS = {
    ("GET", "/me"): None,
    ("PATCH", "/me"): {"model_key": "haiku"},
    ("GET", "/agents"): None,
    ("GET", "/projects"): None,
    ("POST", "/projects"): {"name": "Another novel"},
    ("GET", P): None,
    ("GET", f"{P}/documents"): None,
    ("POST", f"{P}/documents"): {"title": "Chapter 8"},
    ("PUT", f"{P}/documents/order"): lambda story: {"document_ids": story.order},
    ("GET", D): None,
    ("PATCH", D): {"body": "Rewritten by hand."},
    ("DELETE", D): None,
    ("GET", f"{D}/summary-context"): None,
    ("POST", f"{D}/plan"): None,
    ("POST", f"{D}/summary"): None,
    ("POST", f"{D}/story-so-far"): None,
    ("POST", f"{D}/rewrite/stream"): {"instruction": "tighten", "selection": "Elena"},
    ("GET", f"{D}/chat"): None,
    ("POST", f"{D}/chat/stream"): {"content": "Continue."},
    ("POST", f"{D}/chat/messages/{{message_id}}/outcome"): {"outcome": "accepted"},
    ("DELETE", f"{D}/chat"): None,
    ("GET", "/billing/plans"): None,
    ("POST", "/billing/checkout"): {"plan": "pro"},
    ("POST", "/billing/portal"): None,
    ("POST", "/billing/sync"): None,
}

BODY = "Elena reached the gates."


def _app_routes() -> dict:
    from backend.main import app

    # app.routes holds included routers unexpanded; this walks into them.
    # Mounts (the static files) have no methods, so they drop out.
    return {
        (method, route.path): route
        for route in iter_route_contexts(app.routes)
        for method in (route.methods or set()) - {"HEAD"}
    }


def _dependencies(route: RouteContext) -> set:
    calls, stack = set(), [route.dependant]
    while stack:
        dependant = stack.pop()
        calls.add(dependant.call)
        stack.extend(dependant.dependencies)
    return calls


def _id_params(path: str) -> list[str]:
    return re.findall(r"{(\w+)}", path)


GATED = sorted(k for k in CALLS if require_ai_budget in _dependencies(_app_routes()[k]))
PROJECT_SCOPED = sorted(k for k in CALLS if "project_id" in _id_params(k[1]))


@dataclass
class Story:
    user: str
    ids: dict[str, str]
    #: Every document id in the project, in order.
    order: list[str]


async def _seed(client, db, user: str) -> Story:
    """A project with seven written chapters, so the chapter the routes act on
    reads five summaries and a digest. Every earlier summary but the last is
    already written, so a generation on it refreshes one summary and builds the
    digest first: both billed calls behind the one the writer asked for."""
    h = {"Authorization": f"Bearer {user}"}
    project_id = (
        await client.post("/projects", json={"name": f"{user}'s novel"}, headers=h)
    ).json()["project_id"]
    docs = f"/projects/{project_id}/documents"
    chapters = []
    for n in range(1, 8):
        doc = (await client.post(docs, json={"title": f"Chapter {n}"}, headers=h)).json()["id"]
        await client.patch(f"{docs}/{doc}", json={"body": f"Day {n}. {BODY}"}, headers=h)
        chapters.append(doc)
    *earlier, chapter = chapters
    for doc in earlier[:-1]:
        assert (await client.post(f"{docs}/{doc}/summary", headers=h)).status_code == 200

    # A finished turn on the chapter, for the outcome route to name.
    _, reply = chat_storage.add_turn(db, uuid.UUID(chapter), 0, "Hello.", "Hi.", None)
    await db.commit()
    order = [d["id"] for d in (await client.get(docs, headers=h)).json()]
    ids = {"project_id": project_id, "document_id": chapter, "message_id": str(reply.id)}
    return Story(user, ids, order)


async def _call(client, key, story: Story, ids: dict | None = None, user: str | None = None):
    method, path = key
    body = CALLS[key]
    body = body(story) if callable(body) else body
    headers = {"Authorization": f"Bearer {user or story.user}"}
    url = path.format(**(ids or story.ids))
    return await client.request(method, url, json=body, headers=headers)


async def _usage_rows(db) -> int:
    return await db.scalar(select(func.count()).select_from(UsageEvent))


@pytest.fixture(autouse=True)
def budget(monkeypatch):
    monkeypatch.setenv("MONTHLY_BUDGET_USD", "1.00")


@pytest_asyncio.fixture
async def stories(api_client, db, fake_anthropic, summaries_mode):
    """(client, fake, A's story, B's story): two writers, each with a project."""
    a = await _seed(api_client, db, "user_a")
    b = await _seed(api_client, db, "user_b")
    return api_client, fake_anthropic, a, b


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------


def test_every_route_is_public_or_has_a_call_in_the_table():
    served = set(_app_routes())
    assert served - PUBLIC - set(CALLS) == set(), "add the new route to CALLS (or, rarely, PUBLIC)"
    assert set(CALLS) - served == set(), "CALLS names a route the app no longer serves"


def test_the_fake_answers_every_anthropic_client_in_the_backend():
    """Each module that builds a client keeps it as `client`, which is what the
    fake replaces. A client held under any other name would reach the network
    from these tests, and its calls would escape the metering check below."""
    assert {m.__name__ for m in client_modules()} == modules_constructing_a_client()


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(set(_app_routes()) - PUBLIC), ids=" ".join)
async def test_every_route_refuses_a_request_without_a_session(api_client, key):
    method, path = key
    ids = {name: str(uuid.uuid4()) for name in _id_params(path)}
    body = CALLS[key]
    body = body(Story("nobody", ids, [])) if callable(body) else body
    resp = await api_client.request(method, path.format(**ids), json=body)
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Ownership
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", sorted(k for k in set(_app_routes()) - PUBLIC if _id_params(k[1])), ids=" ".join
)
def test_every_route_with_an_id_resolves_it_through_an_owned_project(key):
    """Every id in a path is the project's or sits under it, and the project is
    resolved by `require_project`, which 404s on one the caller does not own.
    Documents and messages are then looked up within that project."""
    assert _id_params(key[1])[0] == "project_id"
    assert require_project in _dependencies(_app_routes()[key])


@pytest.mark.parametrize("key", PROJECT_SCOPED, ids=" ".join)
async def test_one_writer_cannot_reach_anothers_story_through_any_route(stories, db, key):
    """B tries A's ids, then B's own project with A's document, then B's own
    document with A's message: every one is a 404, as if A's did not exist."""
    client, fake, a, b = stories
    params = _id_params(key[1])
    calls, rows = len(fake.calls), await _usage_rows(db)

    for owned in range(len(params)):
        ids = {p: (b if i < owned else a).ids[p] for i, p in enumerate(params)}
        resp = await _call(client, key, b, ids=ids)
        assert resp.status_code == 404, f"B owning {params[:owned]} got {resp.status_code}"

    # Nothing of A's was spent on, read into a prompt, or changed.
    assert len(fake.calls) == calls
    assert await _usage_rows(db) == rows
    docs = f"/projects/{a.ids['project_id']}/documents"
    a_headers = {"Authorization": f"Bearer {a.user}"}
    chapter = await client.get(f"{docs}/{a.ids['document_id']}", headers=a_headers)
    assert chapter.status_code == 200
    assert chapter.json()["body"] == f"Day 7. {BODY}"
    chat = await client.get(f"{docs}/{a.ids['document_id']}/chat", headers=a_headers)
    assert [m["content"] for m in chat.json()["messages"]] == ["Hello.", "Hi."]
    assert [d["id"] for d in (await client.get(docs, headers=a_headers)).json()] == a.order


async def test_a_reorder_cannot_name_another_writers_documents(stories):
    """The one route that takes ids in its body rather than its path."""
    client, _, a, b = stories
    resp = await _call(client, ("PUT", f"{P}/documents/order"), a, ids=b.ids, user=b.user)
    assert resp.status_code == 400
    a_docs = await client.get(
        f"/projects/{a.ids['project_id']}/documents", headers={"Authorization": f"Bearer {a.user}"}
    )
    assert [d["id"] for d in a_docs.json()] == a.order


# ---------------------------------------------------------------------------
# Metering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(CALLS), ids=" ".join)
async def test_a_route_calls_the_model_only_behind_the_budget_gate_and_meters_every_call(
    stories, db, key, monkeypatch
):
    """Run as a writer would, every route that reaches the model is gated, and
    every model call it makes, the implicit summaries and digest included,
    lands on the meter. A gated route that makes no call here means the seed
    no longer exercises it, which would leave this check proving nothing."""
    client, fake, a, _ = stories
    calls, rows = len(fake.calls), await _usage_rows(db)

    async def stripe_checkout_page(*_):  # Checkout would call Clerk and Stripe over the network
        return "https://checkout.stripe.test/session"

    monkeypatch.setattr(billing, "checkout_url", stripe_checkout_page)

    resp = await _call(client, key, a)

    if "text/event-stream" in resp.headers.get("content-type", ""):
        frames = [json.loads(f.removeprefix("data: ")) for f in resp.text.split("\n\n") if f]
        assert frames[-1]["type"] == "done", frames[-1]
    made = len(fake.calls) - calls
    assert await _usage_rows(db) - rows == made
    assert (made > 0) == (key in GATED)


@pytest.mark.parametrize("key", GATED, ids=" ".join)
async def test_a_writer_over_budget_is_refused_before_any_model_call(stories, db, key):
    client, fake, a, _ = stories
    user = (await db.execute(select(User).where(User.clerk_user_id == a.user))).scalar_one()
    db.add(
        UsageEvent(user_id=user.id, model_key="haiku", operation="chat", cost_micro_usd=1_000_001)
    )
    await db.commit()
    calls = len(fake.calls)

    resp = await _call(client, key, a)

    assert resp.status_code == 402
    assert len(fake.calls) == calls
