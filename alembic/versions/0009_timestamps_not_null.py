"""timestamps are NOT NULL, as the models declare

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28

0001 and 0002 created these columns nullable while the models declare them NOT
NULL, so the schema the tests build from the models was not the one deployed.
Every insert path fills them, through the ORM default or the server default, so
the UPDATE should match no rows. It runs so that SET NOT NULL cannot fail on one
that slipped through.
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_COLUMNS = {
    "users": ("created_at",),
    "projects": ("created_at", "updated_at"),
    "chapters": ("created_at", "updated_at"),
    "draft_states": ("updated_at",),
    "documents": ("created_at", "updated_at"),
}


def _set_nullable(nullable: bool) -> None:
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.alter_column(
                    column, existing_type=sa.DateTime(timezone=True), nullable=nullable
                )


def upgrade() -> None:
    for table, columns in _COLUMNS.items():
        for column in columns:
            op.execute(
                sa.text(f"UPDATE {table} SET {column} = CURRENT_TIMESTAMP WHERE {column} IS NULL")
            )
    _set_nullable(False)


def downgrade() -> None:
    _set_nullable(True)
