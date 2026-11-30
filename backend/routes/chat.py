import uuid
from functools import partial
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, StringConstraints, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from backend import chat_storage
from backend.agents.chat import ProposalProgress, ProposalReady, TextDelta, chat_event_stream
from backend.agents.reviewers import REVIEWERS, reviewer_event_stream
from backend.context import build_chapter_state
from backend.db import get_db
from backend.db_models import Project, User
from backend.doc_storage import body_hash
from backend.routes.deps import require_chapter, require_project
from backend.routes.sse import EventStream, cleanup_scope, sse
from backend.usage import Meter, require_ai_budget

router = APIRouter(prefix="/projects/{project_id}/documents/{document_id}/chat", tags=["chat"])


class ChatBody(BaseModel):
    """A message the writer typed, or a specialist pass they ran.

    With `agent` set the content is the reviewer's own message, so the pane and
    the model see the same turn however it was started.
    """

    content: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
        | None
    ) = None
    agent: str | None = None

    @model_validator(mode="after")
    def _one_of(self):
        if self.agent is None and not self.content:
            raise ValueError("Send either `content` or `agent`.")
        if self.agent is not None and self.agent not in REVIEWERS:
            raise ValueError(
                f"Unknown agent {self.agent!r}. Choose one of: {', '.join(REVIEWERS)}."
            )
        return self


class OutcomeBody(BaseModel):
    """What the writer did. For a suggestion set, `indexes` names the fixes;
    omitting it resolves every fix still unreviewed, which is what Accept all
    and Discard all send."""

    outcome: Literal["accepted", "discarded", "stale"]
    indexes: list[int] | None = None


@router.get("")
async def get_chat(
    document_id: uuid.UUID,
    project: Project = Depends(require_project),
    db: AsyncSession = Depends(get_db),
):
    document = await require_chapter(db, project.id, document_id)
    messages = await chat_storage.list_messages(db, document.id)
    return {"messages": [chat_storage.message_out(m) for m in messages]}


@router.post("/stream")
async def chat_stream(
    document_id: uuid.UUID,
    body: ChatBody,
    project: Project = Depends(require_project),
    user: User = Depends(require_ai_budget),
    db: AsyncSession = Depends(get_db),
):
    """Answer one writer message, or run one specialist pass. Both messages are
    written only once the reply is complete, so a failed turn leaves the
    conversation as it was; the usage it billed is written either way."""
    document = await require_chapter(db, project.id, document_id)
    messages = await chat_storage.list_messages(db, document.id)
    if chat_storage.has_pending_proposal(messages):
        raise HTTPException(
            status_code=409,
            detail="Accept or discard the pending suggestions before sending another message.",
        )

    reviewer = REVIEWERS[body.agent] if body.agent else None
    content = reviewer.message if reviewer else body.content

    meter = Meter(db, user, user.model_key)
    async with meter.flushed_on_error():
        state = await build_chapter_state(
            db,
            document,
            user.model_key,
            partial(meter.add, "summarize"),
            for_agent="review" if reviewer else "chat",
        )
    state.update(
        draft=document.body,
        history=chat_storage.history(messages),
        message=content,
    )
    # What the suggestions' offsets are measured against. The editor refuses to
    # apply them over any other text.
    base_hash = body_hash(document.body)

    async def gen():
        reply: list[str] = []
        proposal = None
        events = (
            reviewer_event_stream(reviewer, state, user.model_key, partial(meter.add, "review"))
            if reviewer
            else chat_event_stream(state, user.model_key, partial(meter.add, "chat"))
        )
        try:
            async for event in events:
                if isinstance(event, TextDelta):
                    reply.append(event.text)
                    yield sse({"type": "delta", "text": event.text})
                elif isinstance(event, ProposalProgress):
                    yield sse({"type": "proposal_progress", "mode": event.mode, "text": event.text})
                elif isinstance(event, ProposalReady):
                    proposal = {**event.proposal, "base_hash": base_hash}
                    if proposal["kind"] != "suggestions":
                        proposal["outcome"] = None
            user_message, assistant_message = chat_storage.add_turn(
                db,
                document.id,
                len(messages),
                content,  # pyright: ignore[reportArgumentType] - ChatBody requires content when no agent is set
                "".join(reply).strip(),
                proposal,
                agent=body.agent,
            )
            # Shielded: a hang-up landing after the commit reached the database
            # would roll it back here and have the cleanup write the rows again.
            with anyio.CancelScope(shield=True):
                await meter.flush()  # commits the two messages with the usage
            yield sse(
                {
                    "type": "done",
                    "messages": [
                        chat_storage.message_out(user_message),
                        chat_storage.message_out(assistant_message),
                    ],
                    "usage": (await meter.snapshot()).as_dict(),
                }
            )
        except Exception as e:  # noqa: BLE001 - the stream has started, so any failure goes out as an error event
            # Whatever the calls billed before failing is written before the error goes out.
            with anyio.CancelScope(shield=True):
                await meter.flush()
            yield sse({"type": "error", "detail": str(e)})
        except BaseException:
            # The client went away: the stream was cancelled, or closed at a yield.
            # Close the agent so it reports what its call has used, then write it,
            # even if closing it fails.
            with cleanup_scope():
                try:
                    await events.aclose()
                finally:
                    await meter.flush_abandoned()
            raise

    return EventStream(gen())


@router.post("/messages/{message_id}/outcome")
async def record_outcome(
    document_id: uuid.UUID,
    message_id: uuid.UUID,
    body: OutcomeBody,
    project: Project = Depends(require_project),
    db: AsyncSession = Depends(get_db),
):
    """Record what the writer did with a proposal. The next turn tells the model."""
    document = await require_chapter(db, project.id, document_id)
    message = await chat_storage.get_message(db, document.id, message_id)
    message = await chat_storage.resolve_proposal(db, message, body.outcome, body.indexes)
    return chat_storage.message_out(message)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def clear_chat(
    document_id: uuid.UUID,
    project: Project = Depends(require_project),
    db: AsyncSession = Depends(get_db),
):
    document = await require_chapter(db, project.id, document_id)
    await chat_storage.clear_messages(db, document.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
