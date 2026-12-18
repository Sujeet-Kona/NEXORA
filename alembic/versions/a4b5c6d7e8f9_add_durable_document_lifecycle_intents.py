"""add durable document lifecycle intents

Revision ID: a4b5c6d7e8f9
Revises: 7c8d9e0f1a2b
Create Date: 2026-12-17
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a4b5c6d7e8f9"
down_revision: Union[str, Sequence[str], None] = "7c8d9e0f1a2b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "document_generation_write_intents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("generation_id", sa.String(length=36), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column(
            "status", sa.String(length=20),
            server_default="in_flight", nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_generation_write_intents_scope_expiry",
        "document_generation_write_intents",
        ["generation_id", "status", "expires_at"],
    )

    op.create_table(
        "document_cleanup_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_type", sa.String(length=20), nullable=False),
        sa.Column("generation_id", sa.String(length=36), nullable=True),
        sa.Column("generation_ids", sa.JSON(), nullable=True),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column(
            "status", sa.String(length=20),
            server_default="pending", nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("lease_token", sa.String(length=36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    # Partial indexes avoid PostgreSQL treating NULL values as distinct.
    op.create_index(
        "uq_document_cleanup_generation_scope",
        "document_cleanup_jobs",
        ["generation_id", "document_id", "organization_id"],
        unique=True,
        postgresql_where=sa.text("job_type = 'generation'"),
        sqlite_where=sa.text("job_type = 'generation'"),
    )
    op.create_index(
        "uq_document_cleanup_document_tombstone",
        "document_cleanup_jobs",
        ["document_id", "organization_id"],
        unique=True,
        postgresql_where=sa.text("job_type = 'document'"),
        sqlite_where=sa.text("job_type = 'document'"),
    )
    op.create_index(
        "ix_document_cleanup_jobs_due",
        "document_cleanup_jobs",
        ["status", "next_attempt_at"],
    )
    op.create_index(
        "ix_document_cleanup_jobs_document",
        "document_cleanup_jobs",
        ["document_id", "organization_id", "job_type"],
    )
    op.create_index(
        "ix_document_cleanup_jobs_generation",
        "document_cleanup_jobs",
        ["generation_id", "job_type"],
    )


def downgrade() -> None:
    op.drop_index(
        "uq_document_cleanup_document_tombstone",
        table_name="document_cleanup_jobs",
    )
    op.drop_index(
        "uq_document_cleanup_generation_scope",
        table_name="document_cleanup_jobs",
    )
    op.drop_index(
        "ix_document_cleanup_jobs_generation",
        table_name="document_cleanup_jobs",
    )
    op.drop_index(
        "ix_document_cleanup_jobs_document",
        table_name="document_cleanup_jobs",
    )
    op.drop_index(
        "ix_document_cleanup_jobs_due",
        table_name="document_cleanup_jobs",
    )
    op.drop_table("document_cleanup_jobs")
    op.drop_index(
        "ix_generation_write_intents_scope_expiry",
        table_name="document_generation_write_intents",
    )
    op.drop_table("document_generation_write_intents")
