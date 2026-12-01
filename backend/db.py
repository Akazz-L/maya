from collections.abc import AsyncGenerator
from functools import cache

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@cache
def _get_engine() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    from backend.settings import get_database_url

    # A DB error's message would otherwise quote its bound parameters (a chapter body) into logs and Sentry.
    engine = create_async_engine(get_database_url(), echo=False, hide_parameters=True)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Session factory for code outside the request cycle, such as scripts.

    Route handlers should depend on `get_db` instead; this exists so a script
    does not have to reach into the private engine accessor.
    """
    _, factory = _get_engine()
    return factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with get_session_factory()() as session:
        yield session


async def init_db() -> None:
    """Verify the schema has been migrated. Alembic is the only thing that
    writes DDL; this deliberately does not call create_all, which would be a
    second, competing source of schema truth.

    Checks for alembic_version rather than creating anything, so a database
    that was never migrated fails at startup with an actionable message
    instead of "no such table: users" on the first request.
    """
    from sqlalchemy import inspect

    engine, _ = _get_engine()
    async with engine.connect() as conn:
        migrated = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).has_table("alembic_version")
        )
    if not migrated:
        raise RuntimeError(
            "Database schema is not initialized. Run `make migrate` "
            "(alembic upgrade head) before starting the app."
        )
