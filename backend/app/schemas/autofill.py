"""
Pydantic schemas for Phase 27 External Application Autofill (Phases 27.2 & 27.3).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AutofillPrepareRequest(BaseModel):
    """Payload to initiate an application preparation session."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: uuid.UUID = Field(
        ...,
        description="UUID of the opportunity listing to prepare application for.",
    )
    resume_id: uuid.UUID | None = Field(
        default=None,
        description=(
            "Optional UUID of a specific resume document. "
            "If omitted, latest active resume is selected."
        ),
    )


class FieldOptionSchema(BaseModel):
    """Selectable option for select, radio, or grouped checkbox controls."""

    value: str
    label: str


class FieldLocatorStrategySchema(BaseModel):
    """Stable locator metadata for resilient field interaction."""

    strategy: str
    value: str
    fallback_selectors: list[str] = Field(default_factory=list)


class DetectedFormFieldSchema(BaseModel):
    """Detected ATS application form field metadata."""

    field_key: str
    field_type: str
    label: str
    accessible_name: str
    required: bool = False
    name_attr: str | None = None
    id_attr: str | None = None
    autocomplete: str | None = None
    placeholder: str | None = None
    description: str | None = None
    options: list[FieldOptionSchema] = Field(default_factory=list)
    accept: str | None = None
    locator_strategy: FieldLocatorStrategySchema | None = None


class FieldMappingItemSchema(BaseModel):
    """Candidate-to-form field mapping outcome."""

    field_key: str
    label: str
    field_type: str
    required: bool = False
    candidate_source: str | None = None
    mapped_value: Any = None
    confidence: str = "none"
    mapping_status: str = "unmapped"
    requires_review: bool = False
    reason: str | None = None


class MissingFieldItemSchema(BaseModel):
    """Required form field missing a verified candidate value."""

    field_key: str
    label: str
    field_type: str
    candidate_source: str | None = None
    reason: str


class AutofillPreviewSummarySchema(BaseModel):
    """Aggregated counts and readiness telemetry for an inspected autofill session."""

    total_detected_fields: int = 0
    mapped_count: int = 0
    uncertain_count: int = 0
    missing_required_count: int = 0
    unmapped_count: int = 0
    ready_for_review: bool = False


def extract_inspection_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.3 inspection data stored inside diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("inspection")
    return raw if isinstance(raw, dict) else {}


class AutofillSessionResponse(BaseModel):
    """Structured response detailing the prepared/inspected autofill session."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID = Field(..., description="Unique autofill session identifier.")
    candidate_profile_id: uuid.UUID = Field(..., description="Owner candidate profile UUID.")
    opportunity_id: uuid.UUID = Field(..., description="Target opportunity UUID.")
    resume_id: uuid.UUID | None = Field(None, description="Selected resume UUID.")
    ats_provider: str = Field(..., description="Detected ATS provider ('greenhouse' or 'lever').")
    target_url: str = Field(..., description="Sanitized external application destination URL.")
    status: str = Field(..., description="Current session lifecycle status.")
    normalized_payload: dict[str, Any] = Field(
        ..., description="Standardized candidate field mappings."
    )
    missing_fields: list[str] = Field(
        ..., description="List of unmapped fields or employer questionnaires."
    )
    diagnostic_metadata: dict[str, Any] = Field(..., description="Safe operational diagnostics.")
    expires_at: datetime = Field(..., description="Session expiration timestamp.")
    created_at: datetime = Field(..., description="Session creation timestamp.")
    updated_at: datetime = Field(..., description="Session last updated timestamp.")

    # Phase 27.3 inspection & preview views (hydrated cleanly from diagnostic_metadata)
    form_detected: bool | None = None
    page_title: str | None = None
    inspected_at: str | None = None
    detected_fields: list[DetectedFormFieldSchema] = Field(default_factory=list)
    field_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    missing_required_fields: list[MissingFieldItemSchema] = Field(default_factory=list)
    uncertain_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    preview: AutofillPreviewSummarySchema | None = None

    @model_validator(mode="after")
    def populate_inspection_fields(self) -> AutofillSessionResponse:
        insp = extract_inspection_snapshot(self.diagnostic_metadata)
        if not insp:
            return self

        self.form_detected = insp.get("form_detected")
        self.page_title = insp.get("page_title")
        self.inspected_at = insp.get("inspected_at")

        if "detected_fields" in insp and not self.detected_fields:
            self.detected_fields = [
                DetectedFormFieldSchema.model_validate(item)
                for item in insp.get("detected_fields", [])
            ]
        if "field_mappings" in insp and not self.field_mappings:
            self.field_mappings = [
                FieldMappingItemSchema.model_validate(item)
                for item in insp.get("field_mappings", [])
            ]
        if "missing_required_fields" in insp and not self.missing_required_fields:
            self.missing_required_fields = [
                MissingFieldItemSchema.model_validate(item)
                for item in insp.get("missing_required_fields", [])
            ]
        if "uncertain_mappings" in insp and not self.uncertain_mappings:
            self.uncertain_mappings = [
                FieldMappingItemSchema.model_validate(item)
                for item in insp.get("uncertain_mappings", [])
            ]
        if "preview" in insp and isinstance(insp.get("preview"), dict) and self.preview is None:
            self.preview = AutofillPreviewSummarySchema.model_validate(insp["preview"])

        return self


class DetectedFieldsResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/fields."""

    session_id: uuid.UUID
    ats_provider: str
    target_url: str
    status: str
    form_detected: bool
    page_title: str | None = None
    inspected_at: str | None = None
    fields: list[DetectedFormFieldSchema] = Field(default_factory=list)
    total: int = 0
    notes: list[str] = Field(default_factory=list)


class FieldMappingsResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/mappings."""

    session_id: uuid.UUID
    ats_provider: str
    status: str
    inspected_at: str | None = None
    mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    uncertain_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    mapped_count: int = 0
    uncertain_count: int = 0


class MissingFieldsResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/missing-fields."""

    session_id: uuid.UUID
    status: str
    missing_required_fields: list[MissingFieldItemSchema] = Field(default_factory=list)
    profile_missing_fields: list[str] = Field(default_factory=list)
    total_missing_required: int = 0


class AutofillPreviewResponse(BaseModel):
    """Complete structured autofill preview returned after inspection or via GET /preview."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    ats_provider: str
    target_url: str
    page_url: str | None = None
    page_title: str | None = None
    status: str
    form_detected: bool = False
    inspected_at: str | None = None
    detected_fields: list[DetectedFormFieldSchema] = Field(default_factory=list)
    field_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    uncertain_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    missing_required_fields: list[MissingFieldItemSchema] = Field(default_factory=list)
    summary: AutofillPreviewSummarySchema = Field(default_factory=AutofillPreviewSummarySchema)
    notes: list[str] = Field(default_factory=list)
    expires_at: datetime
