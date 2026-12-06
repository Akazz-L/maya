import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from backend.llm import DEFAULT_MODEL_KEY


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Clerk owns identity (email, password, sessions); this row holds only what
    # Maya needs per writer, keyed by the `sub` of their Clerk session token.
    clerk_user_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # Which of backend.llm.MODELS this writer generates with. A key, not a model
    # ID, so retargeting "opus" at a newer model never touches user rows.
    model_key: Mapped[str] = mapped_column(
        String(16), nullable=False, default=DEFAULT_MODEL_KEY, server_default=DEFAULT_MODEL_KEY
    )
    # Per-user override of the plan's budget, whatever the plan; NULL means "use
    # the plan's". Micro-dollars, the same unit UsageEvent.cost_micro_usd counts in, so a cap
    # and a running total are compared without any float in the path. $5 is
    # 5_000_000 here.
    monthly_budget_micro_usd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Created the first time this writer starts a checkout.
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    projects: Mapped[list["Project"]] = relationship(
        "Project", back_populates="owner", cascade="all, delete-orphan"
    )


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_project_user_name"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    bible_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    outline_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    owner: Mapped["User"] = relationship("User", back_populates="projects")
    chapters: Mapped[list["Chapter"]] = relationship(
        "Chapter", back_populates="project", cascade="all, delete-orphan"
    )
    documents: Mapped[list["Document"]] = relationship(
        "Document", back_populates="project", cascade="all, delete-orphan"
    )


class Chapter(Base):
    __tablename__ = "chapters"
    __table_args__ = (UniqueConstraint("project_id", "number", name="uq_chapter_project_number"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    number: Mapped[int] = mapped_column(nullable=False)
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    draft: Mapped[str | None] = mapped_column(Text, nullable=True)
    issues: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    project: Mapped["Project"] = relationship("Project", back_populates="chapters")
    draft_state: Mapped["DraftState | None"] = relationship(
        "DraftState", back_populates="chapter", uselist=False, cascade="all, delete-orphan"
    )
    summary: Mapped["Summary | None"] = relationship(
        "Summary", back_populates="chapter", uselist=False, cascade="all, delete-orphan"
    )


class Document(Base):
    __tablename__ = "documents"
    # One bible per project. Partial indexes work on both SQLite and PostgreSQL,
    # so the same declaration covers local dev and the Railway deployment.
    __table_args__ = (
        Index(
            "uq_documents_project_bible",
            "project_id",
            unique=True,
            sqlite_where=text("kind = 'bible'"),
            postgresql_where=text("kind = 'bible'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False, default="Untitled")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="chapter")
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    brief: Mapped[str] = mapped_column(Text, nullable=False, default="")
    plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The writer wrote this summary themselves. It is then never replaced
    #: automatically, however far the body drifts from it: a corrected
    #: continuity fact outranks a fresh one the model invented.
    summary_edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: "The story so far", as it stood before THIS chapter: every earlier
    #: chapter outside the summary window, folded into one running digest.
    #: Held per chapter rather than per project because it is a prefix — the
    #: digest read while revising chapter 6 must not contain chapter 30.
    digest: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Hash of the (document id, summary hash) pairs the digest was folded from.
    digest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    digest_edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    position: Mapped[int] = mapped_column(nullable=False, default=0)
    # server_default as well as default, so the migration's raw-SQL backfill and
    # the ORM agree. Without it, an INSERT that bypasses the ORM hits NOT NULL.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now, server_default=func.now()
    )

    project: Mapped["Project"] = relationship("Project", back_populates="documents")


class ChatMessage(Base):
    """One message in a chapter's chat, in conversation order.

    An assistant message may carry a proposal: a change to the chapter body the
    writer has yet to accept or discard. A suggestion-set proposal holds one
    outcome per fix, so resolving one fix leaves the rest pending. `proposal` is
    a JSON column, which does not track in-place mutation, so a change must
    assign a new dict.
    """

    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint("document_id", "position", name="uq_chat_messages_document_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(nullable=False)
    #: user | assistant
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: The specialist reviewer this turn was addressed to (backend.agents.reviewers),
    #: or NULL for an ordinary message the writer typed.
    agent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    proposal: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, server_default=func.now()
    )


class DraftState(Base):
    __tablename__ = "draft_states"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    chapter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chapters.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    step: Mapped[str] = mapped_column(String(20), nullable=False)
    scene_plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    draft: Mapped[str | None] = mapped_column(Text, nullable=True)
    issues: Mapped[list | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    chapter: Mapped["Chapter"] = relationship("Chapter", back_populates="draft_state")


class Summary(Base):
    __tablename__ = "summaries"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    chapter_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chapters.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)

    chapter: Mapped["Chapter"] = relationship("Chapter", back_populates="summary")


class UsageEvent(Base):
    """One billed API call. Append-only; the month's spend is a SUM over these.

    The cost is computed and frozen at write time rather than derived from the
    token counts on read: a change to the price table should not retroactively
    rewrite what a writer has already spent.
    """

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_user_created", "user_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, server_default=func.now()
    )
    model_key: Mapped[str] = mapped_column(String(16), nullable=False)
    #: plan | chat | review | rewrite | summarize | digest (draft, check and revise on
    #: rows written before chat and inline review replaced those routes)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cache_read_input_tokens: Mapped[int] = mapped_column(default=0)
    cache_creation_input_tokens: Mapped[int] = mapped_column(default=0)
    #: Dollars x 1,000,000. An integer so a month's SUM is exact on every backend.
    cost_micro_usd: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class Subscription(Base):
    """A Stripe subscription, mirrored as Stripe last reported it.

    Every row is rewritten from Stripe's current state rather than patched from
    an event, so webhooks arriving late or out of order cannot leave it stale.
    One row per Stripe subscription, not per user: a writer who somehow ends up
    with two is still billed for both, and the plan in effect is chosen from all
    of them.
    """

    __tablename__ = "subscriptions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stripe_subscription_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    stripe_price_id: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Stripe's status: active, trialing, past_due, canceled, unpaid, ...
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: When a cancellation takes effect; NULL while the subscription renews.
    cancel_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
