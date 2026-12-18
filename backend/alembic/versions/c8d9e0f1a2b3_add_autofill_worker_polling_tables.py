"""add_autofill_worker_polling_tables

Migration 0010: Implements Phase 37 Outbound Worker-Polling Architecture:
Creates autofill_workers (registered worker heartbeats and status) and
autofill_worker_jobs (leased single-session automation jobs without raw
resume binaries or unnecessary PII).

Revision ID: c8d9e0f1a2b3
Revises: b3c4d5e6f7a8
Create Date: 2026-12-18 21:05:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c8d9e0f1a2b3"
down_revision: str | Sequence[str] | None = "b3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create autofill_workers and autofill_worker_jobs tables cleanly."""
    op.create_table(
        "autofill_workers",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("worker_name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="idle", nullable=False),
        sa.Column("active_session_id", sa.UUID(), nullable=True),
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["active_session_id"],
            ["autofill_sessions.id"],
            name="fk_autofill_workers_active_session_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_autofill_workers"),
        sa.UniqueConstraint("worker_name", name="uq_autofill_workers_worker_name"),
    )
    op.create_index("ix_autofill_workers_worker_name", "autofill_workers", ["worker_name"])
    op.create_index("ix_autofill_workers_status", "autofill_workers", ["status"])
    op.create_index("ix_autofill_workers_last_seen_at", "autofill_workers", ["last_seen_at"])

    op.create_table(
        "autofill_worker_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("worker_id", sa.UUID(), nullable=True),
        sa.Column("pinned_worker_id", sa.UUID(), nullable=True),
        sa.Column("job_type", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column(
            "request_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "result_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("lease_token", sa.UUID(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="1", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["autofill_sessions.id"],
            name="fk_autofill_worker_jobs_session_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["worker_id"],
            ["autofill_workers.id"],
            name="fk_autofill_worker_jobs_worker_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_autofill_worker_jobs"),
    )
    op.create_index("ix_autofill_worker_jobs_session_id", "autofill_worker_jobs", ["session_id"])
    op.create_index("ix_autofill_worker_jobs_status", "autofill_worker_jobs", ["status"])
    op.create_index("ix_autofill_worker_jobs_expires_at", "autofill_worker_jobs", ["expires_at"])
    op.create_index(
        "ix_autofill_worker_jobs_lease_expires_at",
        "autofill_worker_jobs",
        ["lease_expires_at"],
    )
    op.create_index(
        "ix_unique_active_job_per_session",
        "autofill_worker_jobs",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'claimed', 'running')"),
    )
    op.create_index(
        "ix_unique_running_job_per_worker",
        "autofill_worker_jobs",
        ["worker_id"],
        unique=True,
        postgresql_where=sa.text("worker_id IS NOT NULL AND status IN ('claimed', 'running')"),
    )


def downgrade() -> None:
    """Drop autofill_worker_jobs and autofill_workers tables cleanly."""
    op.drop_index("ix_unique_running_job_per_worker", table_name="autofill_worker_jobs")
    op.drop_index("ix_unique_active_job_per_session", table_name="autofill_worker_jobs")
    op.drop_index("ix_autofill_worker_jobs_lease_expires_at", table_name="autofill_worker_jobs")
    op.drop_index("ix_autofill_worker_jobs_expires_at", table_name="autofill_worker_jobs")
    op.drop_index("ix_autofill_worker_jobs_status", table_name="autofill_worker_jobs")
    op.drop_index("ix_autofill_worker_jobs_session_id", table_name="autofill_worker_jobs")
    op.drop_table("autofill_worker_jobs")

    op.drop_index("ix_autofill_workers_last_seen_at", table_name="autofill_workers")
    op.drop_index("ix_autofill_workers_status", table_name="autofill_workers")
    op.drop_index("ix_autofill_workers_worker_name", table_name="autofill_workers")
    op.drop_table("autofill_workers")
