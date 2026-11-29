# Maya

Maya is a chapter-by-chapter novel-writing assistant.
The backend is FastAPI and SQLAlchemy in `backend/`, and the frontend is React and Vite in `frontend/`.
`README.md` describes the product and the setup.

## Commands

Run every command from the repo root.

- `make check` is the single gate. Run it before you call any change done.
- `make test` runs the backend tests (pytest).
- `make migrate` applies migrations to the local database (`alembic upgrade head`).
- `make install` installs the Python and frontend dependencies.
- `make dev` starts the backend on port 8000 and the frontend on port 5173.

## Where things are

- `backend/main.py` builds the app and holds the `/me` and `/projects` routes.
- `backend/routes/` holds the routers under `/projects/{project_id}`.
- `backend/auth.py` verifies Clerk session tokens, and `docs/auth.md` explains the whole sign-in path.
- `backend/routes/deps.py` holds the ownership checks `require_project` and `require_chapter`.
- `backend/usage.py` holds the budget gate `require_ai_budget` and the usage ledger `Meter`.
- `backend/llm.py` holds the model table, the prices, and `request_params`.
- `backend/agents/` holds one module per agent.
- `backend/db_models.py` is the ORM, and `alembic/versions/` is the schema history.
- `tests/conftest.py` replaces only Clerk's token check. A test signs in as anyone with `Authorization: Bearer user_whoever`.
- `docs/diagrams/README.md` lists the architecture diagrams and says which one to update when you change a file.

## Branches and deploys

`develop` is the default branch, and every PR targets it.
`main` is the Railway staging branch, and a push to it deploys.
Nobody merges into `main` by hand.
The `Promote develop to main` workflow fast-forwards `main` to `develop` once the checks on `develop` are green.

## Hard rules

`.claude/settings.json` blocks the file and command rules below that a permission rule can express.
The rest are yours to keep.

- Never edit a migration that is on `origin/develop`. Add a new one, numbered after the head of `origin/develop`, with the `new-migration` skill.
- Never read or edit `.env*`, `*.db`, or `*.db.bak*`. The deny rule covers `.env.example` too, so name a new variable in your report and let a person add it there.
- Never hand-edit `uv.lock` or `frontend/package-lock.json`. Change dependencies with `uv add` and `uv remove`, or with `npm install` and `npm uninstall` in `frontend/`.
- Every new route authenticates through `get_current_user`.
- A new route under `/projects/{project_id}` takes `project: Project = Depends(require_project)`.
- A route that generates on a chapter also calls `require_chapter(db, project.id, document_id)`.
- Another user's project is a 404, never a 403.
- Every LLM call goes through the budget path that `backend/routes/generate.py` shows.
- The route takes `user: User = Depends(require_ai_budget)` and builds `Meter(db, user, user.model_key)`.
- Every call's usage goes to `meter.add`, and the route ends with `meter.flush()`.
- The agent builds its request with `request_params(model_key, max_tokens=...)`, so every call has a token cap and a price.
- Never force-push, run `git reset --hard`, run `alembic downgrade`, or run `rm -rf`.
- A change in behavior ships with a test that fails without the change.

## Definition of done

A change is done when `make check` passes on your last commit.
Paste the real `make check` output into your report or the PR's `## Verification` section, not a summary of it.
Follow the `verify` skill.
A PR title must be a conventional commit subject (`feat: ...`, `fix(scope): ...`, `chore(deps): ...`).
PRs are squash-merged, so the title becomes the commit on main, and the `PR title` CI check rejects anything else.
Before you open a PR, run the `maya-reviewer` agent on your diff and fix what it finds.
A Stop hook runs `make check` when you stop, and sends you back once with the output if it fails.
