"""store generation-scoped document overview metadata

Revision ID: c6d7e8f9a0b1
Revises: a4b5c6d7e8f9
Create Date: 2026-12-21
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c6d7e8f9a0b1"
down_revision: Union[str, Sequence[str], None] = "a4b5c6d7e8f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "document_processing_generations",
        sa.Column("summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "document_processing_generations",
        sa.Column("topics", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("document_processing_generations", "topics")
    op.drop_column("document_processing_generations", "summary")
