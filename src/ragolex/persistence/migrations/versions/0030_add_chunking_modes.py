"""How a project's files, or one file, are cut into chunks: by size or by structure.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every project keeps today's behaviour: cut by size.
    op.add_column("projects", sa.Column("chunking", sa.String(16), server_default="size",
                                        nullable=False))
    # NULL: the file follows its project.
    op.add_column("files", sa.Column("chunking", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("files", "chunking")
    op.drop_column("projects", "chunking")
