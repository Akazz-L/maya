"""Server-sent event framing shared by the streaming routes."""

import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractContextManager

import anyio
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

#: `X-Accel-Buffering: no` tells a reverse proxy not to buffer the response,
#: which would otherwise hold the tokens back and deliver them in one lump.
_logger = logging.getLogger(__name__)

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

#: Longest a stream's cleanup (closing its model call, writing its usage) may
#: run once the client has gone, so a hung commit cannot pin the task forever.
CLEANUP_SECONDS = 10


def sse(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"


def cleanup_scope() -> anyio.CancelScope:
    """Shielded, because every await in a cancelled scope is cancelled again,
    and bounded by CLEANUP_SECONDS."""
    return anyio.move_on_after(CLEANUP_SECONDS, shield=True)


def flush_scope() -> AbstractContextManager[anyio.CancelScope]:
    """For a stream's own usage write: shielded, so a hang-up landing after the
    commit reached the database cannot roll it back and have the cleanup write
    the rows again; bounded, raising TimeoutError rather than skipping the
    write, so a hung commit fails the stream instead of pinning it."""
    return anyio.fail_after(CLEANUP_SECONDS, shield=True)


class EventStream(StreamingResponse):
    """An SSE response that closes its generator however the response ends,
    then runs `on_close`.

    A client that hangs up while a chunk is being sent leaves the generator
    suspended at a `yield`. Starlette never closes it, so its cleanup would
    wait for the garbage collector, after the next request's budget check.
    One that hangs up before the body is read leaves it never started, so it
    has no cleanup to run at all. `on_close` writes the usage either way: what
    the route collected before streaming, and what closing the generator made
    its model call report. It must be idempotent, since a stream that ended
    normally has already written its usage.
    """

    def __init__(self, content: AsyncGenerator[str], on_close: Callable[[], Awaitable[None]]):
        super().__init__(content, media_type="text/event-stream", headers=SSE_HEADERS)
        self._generator = content
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with cleanup_scope() as cleanup:
                try:
                    await self._generator.aclose()
                finally:
                    await self._on_close()
            if cleanup.cancelled_caught:
                _logger.error(
                    "A stream's cleanup ran past %ss; its usage may be unwritten.", CLEANUP_SECONDS
                )
