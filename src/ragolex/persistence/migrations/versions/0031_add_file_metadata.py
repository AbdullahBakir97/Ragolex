"""Metadata a file carries from its upload, such as its id, kind, status and date.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("files", sa.Column("metadata", postgresql.JSONB(), server_default="{}",
                                     nullable=False))


def downgrade() -> None:
    op.drop_column("files", "metadata")
