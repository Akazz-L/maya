# Backend workflows

Every generation route lives in `backend/routes/generate.py` or `backend/routes/chat.py` under the prefix `/projects/{project_id}/documents/{document_id}`, and every one of them starts the same way: authenticate, resolve the project, refuse if the writer's AI budget is spent, insist the document is a chapter, then assemble agent state.

Every model call runs on the writer's chosen model (`user.model_key`) and reports its token usage to a `Meter` (`backend/usage.py`).
The meter holds that usage in memory and writes it as `usage_events` rows in the same commit that persists the route's own result.
On any failure after a billed call it still writes what was collected, so spend is never dropped with the error.

## Plan

The one non-streaming generation route.

```mermaid
sequenceDiagram
    autonumber
    participant UI as Frontend
    participant R as routes/generate.py
    participant D as routes/deps.py + auth.py
    participant U as usage.py
    participant S as doc_storage.py
    participant C as context.py
    participant A as agents/planner.py
    participant API as Anthropic API
    participant DB as Database

    UI->>R: POST …/plan
    R->>D: require_project(project_id)
    D->>DB: verify Clerk token → load User, load Project
    alt not found or owned by someone else
        D-->>UI: 404 Project not found
    end
    D-->>R: Project

    R->>U: require_ai_budget(user)
    U->>DB: SUM usage_events.cost_micro_usd for this UTC month
    alt spend has reached the budget
        U-->>UI: 402 AI budget for this month is used up
    end
    U-->>R: User

    R->>S: require_chapter → get_document()
    S->>DB: SELECT document scoped to project
    alt kind is bible or note
        R-->>UI: 400 Cannot generate on a {kind} document
    end
    S-->>R: Document

    Note over R,C: build_chapter_state() assembles the agent state dict
    R->>S: get_bible_body(project_id)
    R->>C: build_previous_summaries(project_id, position, model_key, meter.add)
    C-->>R: summaries of earlier chapters (any refreshed one is metered)
    Note right of R: brief ← document.brief<br/>scene_plan ← document.plan or {}

    R->>A: planner_node(state, model_key)
    A->>API: messages.create(**request_params(model_key), tools=[…], tool_choice=forced)
    API-->>A: tool_use block
    alt no tool_use block, or any other failure
        A-->>R: RuntimeError
        R->>DB: meter.flush() — the refreshed summaries were billed, commit
        R-->>UI: 500
    end
    A-->>R: {scene_plan, usage}

    R->>R: meter.add("plan", usage)
    R->>DB: document.plan = …, insert usage_events, commit
    R-->>UI: {"plan": …, "usage": …}
```

**The budget gate is the same on every generation route, and it runs a writer's AI requests one at a time.**
A call's cost lands only when the call finishes, so the gate holds a per-writer lock until the response, stream included, has been sent, and the next request reads the ledger only after that.
A request that starts under the cap always runs to completion, so requests fired at once overshoot by one request, not one per request.
A stream the client abandons is metered too: its call reports what it had used when it was cut off, estimated on the high side where the API has not said yet, and the response writes it before the request ends.
The lock is per process, so this holds while the app runs one uvicorn worker.
Because the gate runs before any `StreamingResponse` exists, a blocked stream fails as a plain `402`, not as an error frame.

**The `usage` in every response is the writer's meter after this call**, so the editor updates its spend without polling.

**Planning is optional.**
Nothing calls the planner except `/plan`; a chapter without a plan is drafted in the chat from its notes, if any, and the writer's message.

**Chapter notes are optional.**
The planner plans from `brief` when the writer wrote some notes, keeping everything they specify.
With no notes it proposes the chapter that most naturally comes next, from the bible and the earlier chapters.

Note what these routes do *not* do: they read the document from the database, not from the request.
Whatever the writer has typed but not yet saved is invisible to them — which is why the frontend saves pending edits before calling one (see [05](05-frontend-flows.md#saving-before-the-server-reads)).

## Chapter chat and review passes

`routes/chat.py` is where drafting and reviewing both happen.
Each turn is one model call (two when a proposal needs correcting), streamed back as reply text plus at most one proposal.
A turn is either a message the writer typed (`{content}`) or a specialist pass they ran from the `+` picker (`{agent}`), which differ only in the prompt and the tools: same endpoint, same storage, same review in the editor.
The route never changes `document.body`; it stores the proposal, and the editor applies it fix by fix as the writer accepts.

```mermaid
sequenceDiagram
    autonumber
    participant UI as Frontend
    participant R as routes/chat.py
    participant CS as chat_storage.py
    participant A as agents/chat.py
    participant API as Anthropic API
    participant DB as Database

    UI->>R: POST …/chat/stream {content} or {agent}
    R->>R: require_project → require_ai_budget → require_chapter
    R->>CS: list_messages(document)
    alt the last reply has any fix still unreviewed
        R-->>UI: 409 Accept or discard the pending suggestions first
    end
    R->>R: build_chapter_state() + draft, history, message<br/>base_hash = sha256(body)<br/>an agent turn takes the reviewer's own message
    R-->>UI: 200 text/event-stream

    alt a specialist pass
        R->>A: reviewer_event_stream(reviewer, state, model_key, meter.add)
        A->>API: messages.stream(system = the pass's rules + bible, chapter, [suggest_fixes])
    else a typed message
        R->>A: chat_event_stream(state, model_key, meter.add)
        A->>API: messages.stream(system = rules + bible, history, chapter + message, tools)
    end
    loop reply text
        API-->>A: text delta
        A-->>R: TextDelta
        R-->>UI: data: {"type":"delta","text":"…"}
    end
    opt write_draft, streamed as it is written
        API-->>A: input_json snapshot
        A-->>R: ProposalProgress
        R-->>UI: data: {"type":"proposal_progress","mode":"…","text":"…"}
    end
    A->>A: build_proposal(body, tool call) → a draft, or fixes located in the body
    alt a fix does not match the chapter, or changes nothing
        A->>API: the reply + a tool_result marked is_error, once
    end
    A-->>R: ProposalReady

    R->>CS: add_turn(message, reply, proposal + base_hash, agent)
    R->>DB: insert both messages and usage_events, commit
    R-->>UI: data: {"type":"done","messages":[user, assistant],"usage":{…}}

    Note over UI: The writer reviews the fixes in the prose, one at a time
    UI->>R: POST …/chat/messages/{id}/outcome {outcome, indexes?}
    R->>DB: that outcome on the named fixes — or on every one still unreviewed<br/>when indexes is omitted, which is what Accept all sends
```

**The error frame exists because the status code is already spent.**
Headers go out before the first token, so nothing after that point can be reported as a 4xx or 5xx; the client must treat an `error` frame as a failed request.
(`X-Accel-Buffering: no` tells a reverse proxy not to buffer the response, which would otherwise hold the tokens back and deliver them in one lump at the end.)

**A failed turn leaves the conversation as it was.**
Both messages are written in the same commit as the usage, and only once the reply is complete.
On an `error` frame nothing but the billed usage is stored, so the writer can simply send again.

**The next message waits for an outcome — every fix's outcome.**
While any fix in the last reply is unreviewed the route answers 409.
What the writer did is stated at the start of the following message, naming which fixes they took, so the model is never asked anything while assuming a discarded change is in the text.

**History is rendered as text.**
Earlier turns go to the model as plain user and assistant messages, with a proposal described (a draft of N words, or its numbered list of fixes and their reasons) rather than replayed as a tool call.
A description states only what was proposed, never what became of it: the assistant turn must render identically before and after the writer reviews it, or resolving a fix would invalidate the cached prompt prefix.
A writer can switch models mid-conversation, and no request depends on how an earlier model's thinking blocks must be replayed.
The rules and the bible come first and the chapter text last, so the stable prefix is cacheable; the model sees the most recent 40 messages.

**Fixes are validated before the writer sees them.**
Every `find` must occur exactly once in the current body, no two fixes may overlap, each needs a one-line `explanation`, and a `replace` identical to its `find` is refused — it would draw an empty diff and ask the writer to accept a no-op.
Every problem in a set is reported together, so one correction can fix them all; a call that fails gets that one correction inside the turn, and a second failure becomes an `error` frame.
Validation also resolves each fix to its offsets in the body, which is what lets the editor draw several at once and splice them one at a time.

**A review pass is not forced to propose anything.**
Its tool is offered, not pinned, so a chapter with nothing wrong comes back as a sentence rather than an invented fix.
Its copy of the schema does require `severity`, because a model told only that the field exists usually omits it, and the card in the margin would then have nothing to colour.

## Summary caching

`build_previous_summaries` in `backend/context.py` is called by every generation route.
Without caching, drafting chapter 12 would summarize eleven chapters from scratch on every single click.

```mermaid
flowchart TD
    START(["build_previous_summaries(project_id, position, model_key, on_usage)"]) --> Q["SELECT documents<br/>kind = 'chapter'<br/>AND position &lt; this one<br/>AND body != ''<br/>ORDER BY position"]
    Q --> CAP["Keep the last MAX_PRIOR_CHAPTERS (10)"]
    CAP --> SPLIT{"For each document:<br/>summary is NULL<br/>or summary_hash != sha256(body)?"}
    SPLIT -->|"no — cache is valid"| REUSE["Reuse document.summary"]
    SPLIT -->|"yes — stale"| STALE["Collect into the stale list"]

    STALE --> ANY{"any stale?"}
    ANY -->|no| OUT
    ANY -->|yes| GATHER["asyncio.gather(summarize_node(d.body, model_key) …, return_exceptions=True)<br/>one concurrent API call per stale document"]
    GATHER --> WRITE["After the gather returns, for each summary that came back:<br/>write summary + summary_hash, on_usage(usage)<br/>then commit"]
    WRITE --> FAILED{"did any summary fail?"}
    FAILED -->|yes| RAISE(["Raise the first failure"])
    FAILED -->|no| OUT
    REUSE --> OUT(["Return summaries, oldest first"])

    style GATHER fill:#fff4e5,stroke:#d08770
```

**Only the API calls run concurrently.** `AsyncSession` is not concurrency-safe, so every database write happens *after* `gather` returns, never inside the coroutines it is awaiting.
For the same reason usage is reported through `on_usage` (the route's `meter.add`), which only appends to a list; the meter writes it later, in one commit.

**A failed summary does not discard its siblings.**
Each summary that came back was a billed call, so it is stored and reported before the first failure is raised.

**The 10-chapter cap is a cost ceiling.**
Without it, the first generation on chapter 30 fires 29 model calls.
With it, the planner and the review passes see the ten most recent chapters — a deliberate trade of long-range continuity for a bounded bill.

**Empty documents are skipped entirely**, so an outlined-but-unwritten chapter in the middle of the book costs nothing and contributes nothing.

## Selection rewrite

`/rewrite/stream` is the one generation route that never writes to the document; the only thing it persists is its usage.
It also skips `build_chapter_state`, so it refreshes no summaries.
The client sends the selected span plus a window of prose on each side; the rewriter returns only the replacement; the client splices it in when the writer accepts, and the ordinary autosave persists it.

```mermaid
sequenceDiagram
    participant B as Browser (RewriteLayer)
    participant R as routes/generate.py
    participant A as agents/rewriter.py
    participant M as Anthropic

    B->>R: POST /rewrite/stream {instruction, selection, before, after}
    R->>R: require_ai_budget · require_chapter · get_bible_body
    R->>A: rewriter_token_stream(state, model_key, meter.add)
    A->>M: messages.stream(system=bible + rules, user=instruction + context + passage)
    loop each token
        M-->>A: text delta
        A-->>R: yield text
        R-->>B: data: {"type":"delta","text"}
    end
    A->>R: on_usage(usage), even when the reply was truncated
    alt completed
        R->>R: meter.flush() — insert usage_events, commit
        R-->>B: data: {"type":"done","body": replacement,"usage":{…}}
    else truncated at max_tokens, or any other failure
        R->>R: meter.flush()
        R-->>B: data: {"type":"error","detail":"…"}
    end
    Note over B: writer reviews the diff in place
    B->>B: Accept → one editor transaction → autosave PATCH /documents/{id}
```

The model never sees the rest of the chapter and never emits it, so everything outside the selection is preserved by construction.
