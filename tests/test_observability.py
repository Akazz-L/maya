"""Sentry, configured as a deploy configures it, reports failures and never a manuscript.

The app runs in a child process because the SDK patches FastAPI when it is
initialized, which in a deploy is at import. In this process the suite has long
since imported the app without a DSN, so its routes were built unpatched.
"""

import json
import pathlib
import subprocess
import sys
import textwrap

import pytest
from sentry_sdk.envelope import Envelope

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: Prose only the writer should ever read: the chapter, and the model's rewrite of it.
MANUSCRIPT = "Elena pressed her palm to the cold iron of the Citadel gate"
REWRITE = "The gate drank the warmth from her hand"

# The prose travels in environment variables: the SDK reports the process's
# arguments, but not its environment.
CHILD = textwrap.dedent(
    """
    import asyncio, json, os, sys

    import httpx
    import pytest
    import sentry_sdk
    from httpx import ASGITransport, AsyncClient
    from sentry_sdk.transport import Transport
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    from backend import auth
    from backend.db_models import Base
    from backend.main import app  # init_sentry() runs here, as in a deploy
    from backend.routes import chat, generate, monitoring
    from tests.fake_anthropic import Reply, install

    manuscript, rewrite = os.environ["MANUSCRIPT"], os.environ["REWRITE"]
    sent = []


    class Capture(Transport):
        def capture_envelope(self, envelope):
            sent.append(envelope.serialize().decode())


    sentry_sdk.get_client().transport = Capture()


    async def verify_session(request):
        return "user_writer"


    async def broken_stream(*args, **kwargs):
        raise RuntimeError("stream broke")
        yield  # an async generator, like the agents' streams


    auth.verify_session = verify_session
    monitoring.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    install(pytest.MonkeyPatch()).reply(Reply(text=[rewrite]))


    async def main():
        engine = create_async_engine(os.environ["DATABASE_URL"])
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
            headers={"Authorization": "Bearer user_writer"},
        ) as c:
            project = (await c.post("/projects", json={"name": "Novel"})).json()["project_id"]
            url = f"/projects/{project}/documents"
            chapter = (await c.post(url, json={"title": "Chapter 1"})).json()["id"]
            await c.patch(f"{url}/{chapter}", json={"body": manuscript})
            await c.post(
                f"{url}/{chapter}/rewrite/stream",
                json={"instruction": "Tighten it.", "selection": manuscript},
            )
            # Both routes catch a failed stream and send it to the client as an SSE error.
            generate.rewriter_token_stream = chat.chat_event_stream = broken_stream
            await c.post(
                f"{url}/{chapter}/rewrite/stream",
                json={"instruction": "Tighten it.", "selection": manuscript},
            )
            await c.post(f"{url}/{chapter}/chat/stream", json={"content": "Thoughts?"})
            header = json.dumps({"dsn": os.environ["VITE_SENTRY_DSN"]})
            tunneled = await c.post("/monitoring", content=f'{header}\\n{{"type":"event"}}\\n{{}}\\n')
            assert tunneled.status_code == 200, tunneled.text
            # The driver rejects the next save, so the error the app raises was built
            # from a statement whose bound parameters hold the new body.
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "CREATE TRIGGER disk_full BEFORE UPDATE ON documents"
                        " BEGIN SELECT RAISE(ABORT, 'disk full'); END"
                    )
                )
            await c.patch(f"{url}/{chapter}", json={"body": f"{manuscript}, and pushed."})
        await engine.dispose()
        sentry_sdk.flush()


    asyncio.run(main())
    with open(sys.argv[1], "w") as f:
        json.dump(sent, f)
    """
)


@pytest.fixture(scope="module")
def sent(tmp_path_factory) -> list[str]:
    """Every envelope the SDK sent, serialized as it would go over the wire."""
    tmp = tmp_path_factory.mktemp("sentry")
    out = tmp / "envelopes.json"
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(out)],
        cwd=tmp,  # away from the repo's .env, which load_dotenv() would otherwise find
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(ROOT),
            "MANUSCRIPT": MANUSCRIPT,
            "REWRITE": REWRITE,
            "SENTRY_DSN": "http://publickey@sentry.invalid/1",
            "VITE_SENTRY_DSN": "http://publickey@sentry.invalid/2",
            "RAILWAY_ENVIRONMENT_NAME": "staging",
            "RAILWAY_GIT_COMMIT_SHA": "0123abc",
            "ANTHROPIC_API_KEY": "sk-ant-unit-tests-only",
            "CLERK_SECRET_KEY": "sk_test_unit_tests_only",
            "DATABASE_URL": f"sqlite+aiosqlite:///{tmp / 'maya.db'}",
        },
        capture_output=True,
        text=True,
        check=False,  # the assert below shows stderr on failure
    )
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text())


def _items(sent: list[str], kind: str) -> list[dict]:
    return [
        json.loads(item.get_bytes())
        for envelope in sent
        for item in Envelope.deserialize(envelope.encode())
        if item.type == kind
    ]


def _span_attributes(sent: list[str]) -> list[dict]:
    return [
        {key: attribute["value"] for key, attribute in span["attributes"].items()}
        for batch in _items(sent, "span")
        for span in batch["items"]
    ]


def _errors(sent: list[str], message: str) -> list[dict]:
    # Matches the root cause, which Sentry lists first, under any exception that wraps it.
    return [e for e in _items(sent, "event") if e["exception"]["values"][0]["value"] == message]


def test_a_crash_is_reported_with_its_route_environment_and_commit(sent):
    [crash] = _errors(sent, "disk full")
    assert crash["transaction"] == "/projects/{project_id}/documents/{document_id}"
    assert (crash["environment"], crash["release"]) == ("staging", "0123abc")


def test_a_failed_generation_stream_is_reported_and_logged(sent):
    # The writer only sees an SSE error event, so this is the only record of it.
    assert sorted(e["transaction"] for e in _errors(sent, "stream broke")) == [
        "/projects/{project_id}/documents/{document_id}/chat/stream",
        "/projects/{project_id}/documents/{document_id}/rewrite/stream",
    ]
    error_logs = {
        log["body"]
        for batch in _items(sent, "log")
        for log in batch["items"]
        if log["level"] == "error"
    }
    assert error_logs == {"Chat stream failed", "Rewrite stream failed"}


def test_sentry_sees_each_generation_but_never_the_manuscript(sent):
    [call] = [a for a in _span_attributes(sent) if a.get("sentry.op") == "gen_ai.chat"]
    # tests.fake_anthropic's default usage.
    assert (call["gen_ai.usage.input_tokens"], call["gen_ai.usage.output_tokens"]) == (100, 50)
    assert not [envelope for envelope in sent if MANUSCRIPT in envelope or REWRITE in envelope]


def test_the_spas_sentry_tunnel_is_neither_traced_nor_logged(sent):
    # Each browser envelope would otherwise cost a backend trace, the forward to Sentry included.
    names = [span["name"] for batch in _items(sent, "span") for span in batch["items"]]
    assert "/projects" in names
    assert not [name for name in names if "/monitoring" in name or "/envelope/" in name]
    logs = [log["body"] for batch in _items(sent, "log") for log in batch["items"]]
    assert not [body for body in logs if "/envelope/" in body]
