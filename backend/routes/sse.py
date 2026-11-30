"""Server-sent event framing shared by the streaming routes."""

import json
from collections.abc import AsyncGenerator

import anyio
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

#: `X-Accel-Buffering: no` tells a reverse proxy not to buffer the response,
#: which would otherwise hold the tokens back and deliver them in one lump.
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


class EventStream(StreamingResponse):
    """An SSE response that closes its generator however the response ends.

    A client that hangs up while a chunk is being sent leaves the generator
    suspended at a `yield`. Starlette never closes it, so its cleanup (writing
    the usage of the call it was streaming) would wait for the garbage
    collector, after the next request's budget check. Closing it here runs that
    cleanup before this request is over.
    """

    def __init__(self, content: AsyncGenerator[str]):
        super().__init__(content, media_type="text/event-stream", headers=SSE_HEADERS)
        self._generator = content

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with cleanup_scope():
                await self._generator.aclose()
