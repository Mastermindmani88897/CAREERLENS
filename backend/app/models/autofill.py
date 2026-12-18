"""
Autofill session ORM model for Phase 27.
Tracks application preparation state, normalized candidate data payload,
unmapped/missing fields, diagnostic telemetry, and expiration.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.candidate import CandidateProfile, Resume
    from app.models.opportunity import Opportunity


class AutofillSession(Base):
    """Application preparation and autofill session entity."""

    __tablename__ = "autofill_sessions"

    __table_args__ = (
        Index("ix_autofill_sessions_candidate_profile_id", "candidate_profile_id"),
        Index("ix_autofill_sessions_opportunity_id", "opportunity_id"),
        Index("ix_autofill_sessions_status", "status"),
        Index("ix_autofill_sessions_expires_at", "expires_at"),
        Index(
            "ix_autofill_sessions_candidate_opp_status",
            "candidate_profile_id",
            "opportunity_id",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    candidate_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("candidate_profiles.id", ondelete="CASCADE"),
        nullable=False,
    )
    opportunity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        nullable=False,
    )
    resume_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("resumes.id", ondelete="SET NULL"),
        nullable=True,
    )
    ats_provider: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    target_url: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(50),
        default="preparation_pending",
        server_default="preparation_pending",
        nullable=False,
    )
    normalized_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    missing_fields: Mapped[list[str]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
    )
    diagnostic_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    candidate_profile: Mapped[CandidateProfile] = relationship(
        "CandidateProfile",
        back_populates="autofill_sessions",
    )
    opportunity: Mapped[Opportunity] = relationship(
        "Opportunity",
        back_populates="autofill_sessions",
    )
    resume: Mapped[Resume | None] = relationship(
        "Resume",
        back_populates="autofill_sessions",
    )
    worker_jobs: Mapped[list[AutofillWorkerJob]] = relationship(
        "AutofillWorkerJob",
        back_populates="session",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<AutofillSession id={self.id} profile_id={self.candidate_profile_id} "
            f"opp_id={self.opportunity_id} provider={self.ats_provider} status={self.status}>"
        )


class AutofillWorker(Base):
    """Registered remote/local Playwright worker connected via outbound HTTPS polling."""

    __tablename__ = "autofill_workers"

    __table_args__ = (
        Index("ix_autofill_workers_status", "status"),
        Index("ix_autofill_workers_last_seen_at", "last_seen_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    worker_name: Mapped[str] = mapped_column(
        String(120),
        unique=True,
        index=True,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default="idle",
        server_default="idle",
        nullable=False,
    )
    active_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("autofill_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    jobs: Mapped[list[AutofillWorkerJob]] = relationship(
        "AutofillWorkerJob",
        back_populates="worker",
    )


class AutofillWorkerJob(Base):
    """
    Durable, leased execution job claimed by an outbound-polling browser worker.
    Never stores raw resume binary data or sensitive candidate PII payloads.
    """

    __tablename__ = "autofill_worker_jobs"

    __table_args__ = (
        Index("ix_autofill_worker_jobs_session_id", "session_id"),
        Index("ix_autofill_worker_jobs_status", "status"),
        Index("ix_autofill_worker_jobs_expires_at", "expires_at"),
        Index("ix_autofill_worker_jobs_lease_expires_at", "lease_expires_at"),
        Index(
            "ix_unique_active_job_per_session",
            "session_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'claimed', 'running')"),
        ),
        Index(
            "ix_unique_running_job_per_worker",
            "worker_id",
            unique=True,
            postgresql_where=text("worker_id IS NOT NULL AND status IN ('claimed', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("autofill_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    worker_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("autofill_workers.id", ondelete="SET NULL"),
        nullable=True,
    )
    pinned_worker_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    job_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default="queued",
        server_default="queued",
        nullable=False,
    )
    # Minimal command flags only (NO resume bytes or sensitive PII stored in DB jobs)
    request_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    result_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    lease_token: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )
    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    session: Mapped[AutofillSession] = relationship(
        "AutofillSession",
        back_populates="worker_jobs",
    )
    worker: Mapped[AutofillWorker | None] = relationship(
        "AutofillWorker",
        back_populates="jobs",
    )
