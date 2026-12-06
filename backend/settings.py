import logging
import os
from decimal import Decimal

from sentry_sdk.utils import BadDsn, Dsn

# `.env` is loaded by the package itself (see backend/__init__.py), so every
# getter below reads an environment that is already populated.

_DEFAULT_MONTHLY_BUDGET_USD = "5.00"


def get_monthly_budget_micro_usd() -> int:
    """Default monthly AI budget, in micro-dollars.

    The default for every user; a non-NULL User.monthly_budget_micro_usd
    overrides it. Read per call rather than cached at import so a redeploy with
    a new value takes effect without special handling in tests.
    """
    dollars = Decimal(os.getenv("MONTHLY_BUDGET_USD", _DEFAULT_MONTHLY_BUDGET_USD))
    return int(dollars * 1_000_000)


def is_ai_budget_disabled() -> bool:
    """Testing deployments: no plan or override budget blocks a generation.

    Spend is still recorded, so the meter keeps counting. Off unless explicitly
    set, so a missing variable can never remove the limits in production.
    """
    return os.getenv("DISABLE_AI_BUDGET", "").strip().lower() in ("1", "true", "yes")


def get_database_url() -> str:
    # Default to an on-disk SQLite file so the app runs with zero setup and
    # persists data across restarts. Override with DATABASE_URL for PostgreSQL.
    url = os.getenv("DATABASE_URL")
    if not url:
        return "sqlite+aiosqlite:///./maya.db"
    return _normalize_async_url(url)


def _normalize_async_url(url: str) -> str:
    """Rewrite a stock Postgres URL to the asyncpg driver SQLAlchemy needs.

    Hosted providers (Railway, Heroku, Fly) hand out `postgres://` or
    `postgresql://`, both of which SQLAlchemy resolves to the *sync* psycopg2
    driver and then rejects under create_async_engine. Left alone this fails at
    startup with a confusing "InvalidRequestError: The asyncio extension
    requires an async driver". Anything already carrying an explicit `+driver`
    is passed through untouched.
    """
    scheme, sep, rest = url.partition("://")
    if not sep or "+" in scheme:
        return url
    if scheme in ("postgres", "postgresql"):
        return f"postgresql+asyncpg://{rest}"
    return url


def get_clerk_secret_key() -> str:
    key = os.getenv("CLERK_SECRET_KEY")
    if not key:
        raise RuntimeError("CLERK_SECRET_KEY environment variable is not set")
    return key


def get_clerk_jwt_key() -> str | None:
    """PEM public key from Clerk's API Keys page. When set, session tokens are
    verified without fetching Clerk's JWKS."""
    return os.getenv("CLERK_JWT_KEY") or None


_DEFAULT_AUTHORIZED_PARTIES = "http://localhost:5173,http://localhost:8000"


def get_clerk_authorized_parties() -> list[str]:
    """Origins a session token may have been minted for (its `azp` claim).

    A token issued to any other site on the same Clerk instance is refused.
    """
    raw = os.getenv("CLERK_AUTHORIZED_PARTIES")
    if raw is None:
        # Railway injects the service's public domain, so a deploy there needs
        # no manual setting.
        if domain := os.getenv("RAILWAY_PUBLIC_DOMAIN"):
            raw = f"https://{domain}"
        # The localhost default would refuse every real writer's token.
        elif get_clerk_secret_key().startswith("sk_live_"):
            raise RuntimeError("CLERK_AUTHORIZED_PARTIES must be set with a production Clerk key")
        else:
            raw = _DEFAULT_AUTHORIZED_PARTIES
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def get_app_url() -> str:
    """Public URL of the app, where Stripe sends a writer back after checkout."""
    return os.getenv("APP_URL", "http://localhost:5173").rstrip("/")


def get_stripe_secret_key() -> str | None:
    """Unset, billing is off: every writer is on the free plan."""
    return os.getenv("STRIPE_SECRET_KEY") or None


def get_stripe_webhook_secret() -> str | None:
    return os.getenv("STRIPE_WEBHOOK_SECRET") or None


def get_sentry_dsn() -> str | None:
    """Unset, monitoring is off: the Sentry SDK is never initialized."""
    return os.getenv("SENTRY_DSN") or None


def get_browser_sentry_dsn() -> Dsn | None:
    """The SPA's DSN, which its build also inlines. Unset, the /monitoring tunnel is off.

    Parsed here so a malformed value fails the deploy instead of every forwarded error.
    """
    raw = os.getenv("VITE_SENTRY_DSN")
    if not raw:
        return None
    try:
        return Dsn(raw)
    except BadDsn as e:
        raise RuntimeError(f"VITE_SENTRY_DSN is not a Sentry DSN: {e}") from e


def validate_settings() -> None:
    """Fail the deploy at startup rather than at the first request."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY environment variable is not set")
    get_clerk_secret_key()
    get_clerk_authorized_parties()
    get_browser_sentry_dsn()
    if is_ai_budget_disabled():
        logging.getLogger(__name__).warning(
            "DISABLE_AI_BUDGET is set: no AI budget is enforced. Never use this in production."
        )
    try:
        get_monthly_budget_micro_usd()
    except ArithmeticError as e:  # decimal.InvalidOperation
        raise RuntimeError("MONTHLY_BUDGET_USD must be a number, e.g. 5.00") from e
