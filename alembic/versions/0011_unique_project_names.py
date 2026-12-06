"""projects: a writer's project names are unique

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06

Two of a writer's projects can no longer share a name.
Existing duplicates keep their oldest project's name and the rest become "<name> (2)", "<name> (3)", ...
so the unique constraint can be added.
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, user_id, name FROM projects ORDER BY created_at, id")
    ).fetchall()
    taken = {(r.user_id, r.name) for r in rows}
    seen: set = set()
    for r in rows:
        if (r.user_id, r.name) not in seen:
            seen.add((r.user_id, r.name))
            continue
        n = 2
        while (r.user_id, f"{r.name[:240]} ({n})") in taken:
            n += 1
        new = f"{r.name[:240]} ({n})"
        taken.add((r.user_id, new))
        conn.execute(sa.text("UPDATE projects SET name = :n WHERE id = :i"), {"n": new, "i": r.id})

    with op.batch_alter_table("projects") as batch:
        batch.create_unique_constraint("uq_project_user_name", ["user_id", "name"])


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.drop_constraint("uq_project_user_name", type_="unique")
