"""Pydantic schemas for the standalone CareerLens Browser Automation Worker."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class WorkerInspectRequest(BaseModel):
    """Single-opportunity form inspection request."""

    session_id: str
    target_url: str
    portal_provider: str = "direct_career"
    headless: bool | None = None
    open_interactive: bool = False


class WorkerFieldSchema(BaseModel):
    field_key: str
    label: str
    accessible_name: str = ""
    field_type: str
    tag_name: str = "input"
    name_attr: str | None = None
    id_attr: str | None = None
    required: bool = False
    placeholder: str | None = None
    description: str | None = None
    autocomplete: str | None = None
    accept: str | None = None
    multiple: bool = False
    disabled: bool = False
    readonly: bool = False
    current_value: str | None = None
    options: list[dict[str, str]] = Field(default_factory=list)
    locator_strategies: list[dict[str, Any]] = Field(default_factory=list)


class WorkerInspectResponse(BaseModel):
    session_id: str
    portal_provider: str
    final_url: str
    page_title: str
    form_detected: bool
    blocked_by_barrier: bool = False
    barrier_reason: str | None = None
    detected_fields: list[WorkerFieldSchema] = Field(default_factory=list)
    session_kept_open: bool = False
    message: str = ""


class WorkerFillItem(BaseModel):
    field_key: str
    label: str
    field_type: str
    required: bool = False
    value: Any = None
    candidate_source: str | None = None
    locator_strategies: list[dict[str, Any]] = Field(default_factory=list)
    overwrite_existing: bool = False


class WorkerResumeAttachment(BaseModel):
    filename: str
    file_type: str
    content_base64: str
    field_key: str | None = None
    locator_strategies: list[dict[str, Any]] = Field(default_factory=list)


class WorkerFillRequest(BaseModel):
    """Single-session automated form population request (never submits)."""

    session_id: str
    target_url: str
    portal_provider: str = "direct_career"
    headless: bool | None = None
    keep_browser_open: bool = True
    fields: list[WorkerFillItem] = Field(default_factory=list)
    resume: WorkerResumeAttachment | None = None


class WorkerFieldOutcome(BaseModel):
    field_key: str
    label: str
    field_type: str
    mapping_source: str | None = None
    status: str
    verified: bool = False
    reason: str | None = None


class WorkerFillResponse(BaseModel):
    session_id: str
    final_url: str
    page_title: str
    form_detected: bool
    blocked_by_barrier: bool = False
    barrier_reason: str | None = None
    filled_count: int = 0
    verified_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    resume_status: str = "not_applicable"
    resume_reason: str | None = None
    field_results: list[WorkerFieldOutcome] = Field(default_factory=list)
    session_kept_open: bool = False
    message: str = ""


class WorkerVerifyPortalRequest(BaseModel):
    """Inspect currently open employer portal page after user manually clicks Submit."""

    session_id: str
    target_url: str
    portal_provider: str = "direct_career"
    wait_seconds: float = Field(default=1.5, ge=0.0, le=10.0)


class WorkerVerifyPortalResponse(BaseModel):
    session_id: str
    verification_status: str
    submitted_verified: bool = False
    current_url: str = ""
    page_title: str = ""
    confirmation_reference: str | None = None
    evidence: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    manual_intervention_reason: str | None = None
    message: str = ""
    session_closed: bool = False
