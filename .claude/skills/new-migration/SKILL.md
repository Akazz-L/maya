---
name: new-migration
description: Add an Alembic migration to Maya, numbered after the head of origin/develop, and prove it on a fresh database. Use whenever you change backend/db_models.py or the schema.
---

# Add a migration

Migrations on `origin/develop` have run against real databases, so you never edit one.
You add a new file whose number follows the head of `origin/develop`.

## Number it against origin/develop

1. Run `git fetch origin` and `git rebase origin/develop`.
2. Run `git ls-tree --name-only origin/develop alembic/versions/ | sort | tail -n 1` to find the head. For `alembic/versions/0008_clerk_auth.py`, the head is `0008` and your migration is `0009`.
3. Run `uv run alembic revision --rev-id 0009 -m "what the migration does"`.
4. Open the new file and confirm that `down_revision` is the head from step 2.
5. Write the docstring the way `0008_clerk_auth.py` does, with a paragraph on why the schema changes.
6. Write `downgrade()` too, even though agents may not run `alembic downgrade`.

If you use `--autogenerate`, delete every operation that your change did not cause.
If `origin/develop` gains a migration before yours merges, rebase, then rename your file, bump `revision`, and point `down_revision` at the new head.

## Prove it on a fresh database

Run these from the repo root, in one shell:

```sh
export DATABASE_URL="sqlite+aiosqlite:////tmp/maya-migration-$(date +%s).db"
uv run alembic heads
uv run alembic upgrade head
uv run alembic check
```

- `alembic heads` prints exactly one line, your revision followed by `(head)`.
- `alembic upgrade head` runs every migration from an empty database without an error.
- `alembic check` reports no operation that your change caused.

`alembic check` can already fail on `origin/develop` because of older drift between the models and the migrations.
Run the same check on `origin/develop` and compare the two outputs:

```sh
base="$(mktemp -d)/maya"
git worktree add --detach "$base" origin/develop
(cd "$base" && export DATABASE_URL="sqlite+aiosqlite:////tmp/maya-base-$(date +%s).db" && uv run alembic upgrade head && uv run alembic check)
git worktree remove --force "$base"
```

Your branch may report only the operations that `origin/develop` reports.
Paste both outputs into the PR's `## Verification` section.

## Finish

1. In `.claude/settings.json`, add an `Edit(/alembic/versions/<file>)` deny rule for the `origin/develop` head from step 2, if it has none. Leave your own migration editable until it merges.
2. Update `docs/diagrams/02-backend-data-model.md` if a table or a column changed.
3. Follow the `verify` skill.
