"""Anthropic's Messages API, faked at the HTTP boundary.

The agents keep real `anthropic.AsyncAnthropic` clients and only the transport
under them is swapped, so the SDK's own SSE parsing and message accumulation run
as they do in production. A test scripts the replies it cares about; any other
request gets a default reply shaped to what it asked for.
"""

import asyncio
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
import httpx2

_BACKEND = Path(__file__).parent.parent / "backend"

#: What the planner's forced tool call returns when a test does not script one.
DEFAULT_PLAN = {
    "goal": "Elena reaches the Citadel",
    "pov_character": "Elena",
    "location": "The Citadel gates",
    "beats": ["She arrives", "She is refused"],
    "sensory_anchor": "Cold iron",
    "opening_image": "The gates at dusk",
    "closing_image": "The gates shut",
}


@dataclass
class Reply:
    """One assistant message: sent as SSE when the request streams, as JSON when not."""

    text: list[str] = field(default_factory=list)
    #: (name, input) of a tool call after the text.
    tool: tuple[str, dict] | None = None
    stop_reason: str = "end_turn"
    input_tokens: int = 100
    output_tokens: int = 50
    #: Send this many SSE events, then an `overloaded_error` in place of the rest.
    fail_after: int | None = None
    #: Send this many SSE events, then never send another, as a model still thinking.
    hang_after: int | None = None
    #: Never answer at all: the call is sent and its response headers never come.
    hang_before_headers: bool = False
    #: Refuse the call with this error status instead of answering it.
    error_status: int | None = None

    def message(self, model: str) -> dict:
        content: list[dict] = [{"type": "text", "text": "".join(self.text)}] if self.text else []
        if self.tool:
            name, tool_input = self.tool
            content.append(
                {"type": "tool_use", "id": "toolu_fake", "name": name, "input": tool_input}
            )
        return {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": self.stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens},
        }

    def events(self, model: str) -> list[dict]:
        start = {**self.message(model), "content": [], "stop_reason": None}
        start["usage"] = {"input_tokens": self.input_tokens, "output_tokens": 0}
        events = [{"type": "message_start", "message": start}]
        index = 0
        if self.text:
            events.append(_block_start(index, {"type": "text", "text": ""}))
            events += [_delta(index, {"type": "text_delta", "text": t}) for t in self.text]
            events.append({"type": "content_block_stop", "index": index})
            index += 1
        if self.tool:
            name, tool_input = self.tool
            raw = json.dumps(tool_input)
            events.append(
                _block_start(
                    index, {"type": "tool_use", "id": "toolu_fake", "name": name, "input": {}}
                )
            )
            # Small fragments, as the API sends them, so partial-JSON parsing is exercised.
            events += [
                _delta(index, {"type": "input_json_delta", "partial_json": raw[i : i + 12]})
                for i in range(0, len(raw), 12)
            ]
            events.append({"type": "content_block_stop", "index": index})
        events.append(
            {
                "type": "message_delta",
                "delta": {"stop_reason": self.stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": self.output_tokens},
            }
        )
        events.append({"type": "message_stop"})
        if self.fail_after is not None:
            overloaded = {
                "type": "error",
                "error": {"type": "overloaded_error", "message": "Overloaded"},
            }
            events = events[: self.fail_after] + [overloaded]
        return events

    def sse(self, model: str) -> bytes:
        return "".join(
            f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in self.events(model)
        ).encode()


async def _hanging(sse: bytes, events: int, hanging: asyncio.Event):
    if events:
        yield b"".join(chunk + b"\n\n" for chunk in sse.split(b"\n\n")[:events])
    hanging.set()
    await asyncio.Event().wait()


def _block_start(index: int, block: dict) -> dict:
    return {"type": "content_block_start", "index": index, "content_block": block}


def _delta(index: int, delta: dict) -> dict:
    return {"type": "content_block_delta", "index": index, "delta": delta}


def _default_reply(request: dict) -> Reply:
    choice = request.get("tool_choice") or {}
    if choice.get("type") == "tool" and choice.get("name") == "create_scene_plan":
        return Reply(tool=("create_scene_plan", DEFAULT_PLAN))
    return Reply(text=["Noted."])


class FakeAnthropic:
    def __init__(self):
        #: The body of every Messages API call, in order.
        self.calls: list[dict] = []
        self._script: list[Reply] = []
        #: Set once a `hang_after` reply has sent its events and gone quiet.
        self.hanging = asyncio.Event()

    def reply(self, *replies: Reply) -> None:
        """Answer the next calls with these, in order; later calls get the default."""
        self._script.extend(replies)

    async def handle(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/messages", f"unexpected API call: {request.url}"
        body = json.loads(request.content)
        self.calls.append(body)
        reply = self._script.pop(0) if self._script else _default_reply(body)
        if reply.hang_before_headers:
            self.hanging.set()
            await asyncio.Event().wait()
        if reply.error_status:
            error = {"type": "api_error", "message": "Refused by the test."}
            return httpx2.Response(reply.error_status, json={"type": "error", "error": error})
        if body.get("stream"):
            sse = reply.sse(body["model"])
            if reply.hang_after is not None:
                sse = _hanging(sse, reply.hang_after, self.hanging)
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse)
        return httpx2.Response(200, json=reply.message(body["model"]))


def client_modules() -> list:
    """Every backend module holding an Anthropic client, once the app is imported."""
    import backend.main  # noqa: F401  (imports every agent, so every client exists)

    return [
        module
        for name, module in sorted(sys.modules.items())
        if name.startswith("backend.")
        and isinstance(getattr(module, "client", None), anthropic.AsyncAnthropic)
    ]


def modules_constructing_a_client() -> set[str]:
    """Backend modules whose source builds an Anthropic client, by dotted name."""
    return {
        ".".join(path.relative_to(_BACKEND.parent).with_suffix("").parts)
        for path in _BACKEND.rglob("*.py")
        if "Anthropic(" in path.read_text()
    }


def install(monkeypatch) -> FakeAnthropic:
    fake = FakeAnthropic()
    client = anthropic.AsyncAnthropic(
        api_key="sk-ant-test",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handle)),
    )
    for module in client_modules():
        monkeypatch.setattr(module, "client", client)
    return fake
