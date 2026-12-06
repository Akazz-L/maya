import logging
import os
import re

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration, ignore_logger

from backend.settings import get_sentry_dsn


def init_sentry() -> None:
    """Send errors, traces and logs to Sentry when SENTRY_DSN is set.

    Call before the app is built, so the SDK's FastAPI patches reach every route.
    """
    dsn = get_sentry_dsn()
    if not dsn:
        # Not initialized at all, so the SDK patches nothing in dev and tests.
        return
    sentry_sdk.init(
        dsn=dsn,
        environment=os.getenv("RAILWAY_ENVIRONMENT_NAME", "local"),
        # The SDK does not read Railway's variable. Unset, it falls back to the local git commit.
        release=os.getenv("RAILWAY_GIT_COMMIT_SHA"),
        # shortcut: traces every request, fine at today's traffic; lower it when the span quota binds.
        traces_sample_rate=1.0,
        # The SPA's Sentry tunnel: a trace per forwarded envelope would be noise that doubles the span count.
        # Matched on the name the request span starts with, the URL, before the route is known.
        ignore_spans=[re.compile(r"(https?://[^/]+)?/monitoring")],
        # Manuscripts are private, so nothing that can carry a writer's text leaves for Sentry:
        # request bodies, prompts and completions, frame locals, SQL parameters.
        data_collection={
            "user_info": False,
            "http_bodies": [],
            "gen_ai": {"inputs": False, "outputs": False},
            "stack_frame_variables": False,
            "database_query_data": False,
        },
        # Sends `logging` records at INFO and above as Sentry Logs, and ERROR records as issues too,
        # so a failure a route catches and logs is still reported. SDK 3 does not add it by default.
        integrations=[LoggingIntegration(event_level=logging.ERROR)],
    )
    # Request spans already record every request.
    ignore_logger("uvicorn.access")
    # httpx logs each request at INFO: every envelope the SPA's tunnel forwards, and Clerk's and
    # Stripe's API calls, whose spans already record them. Anthropic logs under httpx2 and still reaches Sentry.
    ignore_logger("httpx")
