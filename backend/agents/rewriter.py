from collections.abc import AsyncGenerator, Callable

import anthropic

from backend.llm import Usage, request_params, unbilled, usage_from, usage_so_far

client = anthropic.AsyncAnthropic()


class RewriteTruncatedError(RuntimeError):
    """The model hit max_tokens before finishing the passage; the partial reply is unusable."""


def _build_rewrite_messages(state: dict) -> tuple[str, str]:
    """Build (system_prompt, user_content) for a span rewrite.

    The model sees only the selected passage plus read-only context and must
    return only the replacement. The surrounding text is spliced back in
    client-side, so everything outside the selection is preserved by
    construction rather than by trusting the model.
    """
    from backend.agents.chat import plan_text

    bible = state["story_bible"]
    chapter = state.get("chapter", "")
    plan = state.get("scene_plan") or {}

    system_prompt = (
        "You are rewriting a passage of literary fiction.\n"
        "Follow the voice and prose rules given in the story bible below.\n\n"
        f"STORY BIBLE:\n{bible}\n\n"
        f"THE CHAPTER THIS PASSAGE IS FROM (for continuity; do not rewrite it):\n"
        f"{chapter or '(not provided)'}\n\n"
        f"SCENE PLAN:\n{plan_text(plan)}\n\n"
        "Rewrite ONLY the passage marked PASSAGE TO REWRITE, following the instruction.\n"
        "The context before and after is shown for continuity only: do not rewrite or repeat it.\n"
        "Your reply must begin where the passage begins and end where the passage ends. "
        "Do not repeat any of the context before or continue into the context after.\n"
        "Write only the replacement prose. No commentary, no meta-text, no titles."
    )
    user_content = (
        f"INSTRUCTION:\n{state['instruction']}\n\n"
        f"CONTEXT BEFORE (do not rewrite):\n{state['before']}\n\n"
        f"PASSAGE TO REWRITE:\n{state['selection']}\n\n"
        f"CONTEXT AFTER (do not rewrite):\n{state['after']}"
    )
    return system_prompt, user_content


async def rewriter_token_stream(
    state: dict, model_key: str, on_usage: Callable[[Usage], None]
) -> AsyncGenerator[str]:
    """Yield replacement text deltas as the model writes them. Owns the API
    call only; SSE framing is the endpoint's responsibility.

    Usage arrives through `on_usage` once the stream ends — including when the
    rewrite is rejected as truncated below, since the call was billed either way.
    """
    system_prompt, user_content = _build_rewrite_messages(state)

    stream = None
    try:
        async with client.messages.stream(
            **request_params(model_key, max_tokens=4096),
            system=system_prompt,
            messages=[{"role": "user", "content": user_content}],
        ) as stream:
            async for text in stream.text_stream:
                yield text
            final = await stream.get_final_message()
    except BaseException as error:
        # The client went away, or the API failed, before the final message.
        # What the call used was still billed, unless the API refused it.
        if not unbilled(stream, error):
            on_usage(usage_so_far(stream, system_prompt + user_content))
        raise
    on_usage(usage_from(final))

    # A reply cut off at max_tokens ends mid-passage. Splicing that over the
    # writer's prose would quietly delete the tail of their selection, so
    # fail instead and let the client keep the original.
    if final.stop_reason == "max_tokens":
        raise RewriteTruncatedError(
            "The rewrite was cut off before the passage ended. Select a shorter passage."
        )
