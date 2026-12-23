"""Pydantic schemas for the Phase 37 Outbound Worker-Polling Bridge."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkerHeartbeatRequest(BaseModel):
    """Outbound worker heartbeat updating presence without exposing secrets or PII."""

    model_config = ConfigDict(extra="forbid")

    worker_name: str = Field(min_length=2, max_length=120)
    status: Literal["idle", "busy"] = "idle"
    active_session_id: uuid.UUID | None = None
    capabilities: dict[str, Any] = Field(default_factory=dict)


class WorkerHeartbeatResponse(BaseModel):
    worker_id: uuid.UUID
    worker_name: str
    status: str
    poll_after_seconds: int
    server_time: datetime


class WorkerClaimRequest(BaseModel):
    """Authenticated request from laptop worker to claim at most one queued job."""

    model_config = ConfigDict(extra="forbid")

    worker_name: str = Field(min_length=2, max_length=120)
    active_session_id: uuid.UUID | None = None


class WorkerClaimedJobPayload(BaseModel):
    """
    Ephemeral job execution payload delivered over authenticated HTTPS only at claim time.
    Contains mapped fields and authorized resume attachment base64 (never stored in worker_jobs).
    """

    job_id: uuid.UUID
    lease_token: uuid.UUID
    lease_expires_at: datetime
    expires_at: datetime
    job_type: str
    session_id: uuid.UUID
    target_url: str
    portal_provider: str
    open_interactive: bool = True
    keep_browser_open: bool = True
    wait_seconds: float = 1.5
    fields: list[dict[str, Any]] = Field(default_factory=list)
    resume: dict[str, Any] | None = None
    resume_unavailable_reason: str | None = None


class WorkerClaimResponse(BaseModel):
    """Returns HTTP 200 with job=null when no eligible job is queued."""

    job: WorkerClaimedJobPayload | None = None
    poll_after_seconds: int = 10


class WorkerJobHeartbeatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker_name: str = Field(min_length=2, max_length=120)
    lease_token: uuid.UUID


class WorkerJobHeartbeatResponse(BaseModel):
    job_id: uuid.UUID
    status: str
    lease_expires_at: datetime
    should_abort: bool = False


class WorkerJobResultRequest(BaseModel):
    """Sanitized automation outcome posted back by the laptop worker under its lease_token."""

    model_config = ConfigDict(extra="forbid")

    worker_name: str = Field(min_length=2, max_length=120)
    lease_token: uuid.UUID
    success: bool = True
    error_message: str | None = Field(default=None, max_length=1000)
    inspect_result: dict[str, Any] | None = None
    fill_result: dict[str, Any] | None = None
    verify_result: dict[str, Any] | None = None
    close_result: dict[str, Any] | None = None


class WorkerJobResultResponse(BaseModel):
    job_id: uuid.UUID
    session_id: uuid.UUID
    status: str
    accepted: bool = True
    next_poll_seconds: int = 10
