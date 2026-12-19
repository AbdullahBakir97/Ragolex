"""Which of a repository's files a source keeps: include and exclude globs, and a size limit.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty: every existing source keeps what it kept.
    for column in ("include", "exclude"):
        op.add_column("sources", sa.Column(column, postgresql.ARRAY(sa.Text()),
                                           server_default=sa.text("'{}'"), nullable=False))
    op.add_column("sources", sa.Column("max_file_kb", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("sources", "max_file_kb")
    for column in ("exclude", "include"):
        op.drop_column("sources", column)
