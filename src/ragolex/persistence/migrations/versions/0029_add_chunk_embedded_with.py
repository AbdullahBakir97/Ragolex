"""Keep what each chunk's embedding was made with, so `ragolex reembed` can redo stale ones.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # NULL for embeddings made before: `ragolex reembed` treats them as stale.
    op.add_column("chunks", sa.Column("embedded_with", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("chunks", "embedded_with")
