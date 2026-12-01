"""Model catalogue, per-model request parameters, and token accounting.

One module owns everything that differs between the three models a writer can
pick. Callers name a *key* ("haiku"), never a model ID: a model bump is then a
one-line edit here rather than a data migration over every row that recorded
which model it used.
"""

import json
import math
from dataclasses import dataclass, replace
from decimal import Decimal

import anthropic

# Cache reads bill at a tenth of the input rate; cache writes at 1.25x. The chat
# caches its stable layers — rules and bible, the story so far, the voice sample
# — so both counts are live and the meter has to price them apart.
_CACHE_READ_RATE = Decimal("0.1")
_CACHE_WRITE_RATE = Decimal("1.25")

# Adaptive thinking spends tokens out of max_tokens before the first word of
# output. Left at a call's own ceiling (4096 for a chapter, 1024 for a scene
# plan), the answer could be cut off mid-sentence or mid-tool-call, so thinking
# models get this much headroom on every call.
_THINKING_HEADROOM = 8000


@dataclass(frozen=True)
class ModelSpec:
    id: str
    label: str
    #: Shown beside the label in the picker, so the cost of the choice is legible.
    hint: str
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal
    #: True for the Claude 5 generation, which runs adaptive thinking and
    #: supports `output_config.effort`.
    thinks: bool


MODELS: dict[str, ModelSpec] = {
    "haiku": ModelSpec(
        id="claude-haiku-4-5",
        label="Haiku 4.5",
        hint="fastest, cheapest",
        input_usd_per_mtok=Decimal("1.00"),
        output_usd_per_mtok=Decimal("5.00"),
        thinks=False,
    ),
    "sonnet": ModelSpec(
        id="claude-sonnet-5",
        label="Sonnet 5",
        hint="2x the cost of Haiku",
        input_usd_per_mtok=Decimal("2.00"),
        output_usd_per_mtok=Decimal("10.00"),
        thinks=True,
    ),
    "opus": ModelSpec(
        id="claude-opus-5",
        label="Opus 5",
        hint="best prose, 5x the cost of Haiku",
        input_usd_per_mtok=Decimal("5.00"),
        output_usd_per_mtok=Decimal("25.00"),
        thinks=True,
    ),
}

DEFAULT_MODEL_KEY = "haiku"


def spec_for(model_key: str) -> ModelSpec:
    try:
        return MODELS[model_key]
    except KeyError:
        raise ValueError(f"Unknown model key {model_key!r}") from None


@dataclass(frozen=True)
class Usage:
    """What one API call consumed. Mirrors the four fields of `message.usage`."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


def usage_from(message) -> Usage:
    """Read usage off a Message or a stream's final message.

    The cache fields are absent or None on responses that used no caching, so
    every one is coerced rather than read directly.
    """
    raw = message.usage
    return Usage(
        input_tokens=getattr(raw, "input_tokens", 0) or 0,
        output_tokens=getattr(raw, "output_tokens", 0) or 0,
        cache_read_input_tokens=getattr(raw, "cache_read_input_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(raw, "cache_creation_input_tokens", 0) or 0,
    )


def billable_token_estimate(text: str) -> int:
    """A token count that errs high: three ASCII characters a token, where
    English prose runs nearer four, and a token for every other character,
    where CJK text runs about one."""
    other = sum(1 for c in text if not c.isascii())
    return math.ceil((len(text) - other) / 3) + other


def unbilled(stream, error: BaseException) -> bool:
    """Whether a call that failed before its final message cost nothing: the
    API answered it with an error status, so it never started streaming."""
    return stream is None and isinstance(error, anthropic.APIStatusError)


def usage_so_far(stream, request: str) -> Usage:
    """What a stream stopped before its final message has used so far.

    `stream` is None when the call never got its response headers. Input and
    cache tokens are exact once `message_start` has arrived; before it they are
    estimated from `request`, the text the call sent. Output is
    reported only at the end, so it is estimated from what was written. Both
    estimates err high, so a reply abandoned on purpose never comes out cheaper
    than one read to the end.
    """
    snapshot = stream._current_snapshot_or_none() if stream is not None else None
    if snapshot is None:
        return Usage(input_tokens=billable_token_estimate(request))
    written = billable_token_estimate(
        "".join(
            json.dumps(block.input)
            if block.type == "tool_use"
            else getattr(block, "text", None) or getattr(block, "thinking", None) or ""
            for block in snapshot.content
        )
    )
    usage = usage_from(snapshot)
    return replace(usage, output_tokens=max(usage.output_tokens, written))


def cost_usd(model_key: str, usage: Usage) -> Decimal:
    """Price one call, in dollars, rounded to the microdollar.

    Callers store the result rather than recomputing it later: a price change
    should not retroactively rewrite what a writer has already spent.
    """
    spec = spec_for(model_key)
    tokens = (
        usage.input_tokens
        + usage.cache_read_input_tokens * _CACHE_READ_RATE
        + usage.cache_creation_input_tokens * _CACHE_WRITE_RATE
    ) * spec.input_usd_per_mtok + usage.output_tokens * spec.output_usd_per_mtok
    return (tokens / Decimal(1_000_000)).quantize(Decimal("0.000001"))


def request_params(model_key: str, *, max_tokens: int) -> dict:
    """The per-model half of a messages.create/stream call.

    `max_tokens` is what the call's own output needs; a thinking model is given
    headroom on top of it.
    """
    spec = spec_for(model_key)
    params: dict = {"model": spec.id, "max_tokens": max_tokens}

    if not spec.thinks:
        # Haiku 4.5 does not think and has no effort control, so the defaults
        # are the whole request.
        return params

    # Sonnet 5 and Opus 5 think adaptively by default, and that stays on for
    # every call, the forced tool calls included: with thinking disabled these
    # models occasionally write a tool call as plain text instead of a tool_use
    # block, which the planner and checker then reject. Low effort keeps the
    # thinking shallow instead; neither a scene plan nor a paragraph of fiction
    # is a reasoning problem, and effort is what we pay for.
    params["output_config"] = {"effort": "low"}
    params["max_tokens"] = max_tokens + _THINKING_HEADROOM
    return params
