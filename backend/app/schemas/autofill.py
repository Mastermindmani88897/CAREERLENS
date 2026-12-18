"""
Pydantic schemas for Phase 27 External Application Autofill (Phases 27.2 - 27.6).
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


class AutofillExecuteRequest(BaseModel):
    """Optional configuration payload when triggering Phase 27.4 form population."""

    model_config = ConfigDict(extra="forbid")

    overwrite_existing: bool = Field(
        default=False,
        description="Whether to overwrite non-empty fields already populated on the page.",
    )
    force: bool = Field(
        default=False,
        description="Re-run execution even if fields were already populated on this session.",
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


class FieldExecutionResultSchema(BaseModel):
    """Per-field execution result recorded during Phase 27.4 autofill execution."""

    field_key: str
    label: str
    field_type: str
    mapping_source: str | None = None
    status: str
    reason: str | None = None
    verified: bool = False


class ResumeAttachmentResultSchema(BaseModel):
    """Safe resume attachment status summary (without internal storage paths)."""

    status: str = "not_applicable"
    resume_id: str | None = None
    filename: str | None = None
    file_type: str | None = None
    reason: str | None = None


class ExecutionSummarySchema(BaseModel):
    """Aggregate execution counts and non-submission guarantee."""

    total_detected_fields: int = 0
    filled_count: int = 0
    verified_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    resume_attachment_status: str = "not_applicable"
    submitted: bool = False


class AutofillExecutionResponse(BaseModel):
    """Full Phase 27.4 execution status, summary, resume attachment, and field results."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    ats_provider: str
    target_url: str
    page_url: str | None = None
    status: str
    executed_at: str | None = None
    summary: ExecutionSummarySchema = Field(default_factory=ExecutionSummarySchema)
    resume_attachment: ResumeAttachmentResultSchema = Field(
        default_factory=ResumeAttachmentResultSchema
    )
    field_results: list[FieldExecutionResultSchema] = Field(default_factory=list)
    submitted: bool = False
    notice: str = (
        "Application form fields have been populated for candidate review. "
        "External application was NOT submitted."
    )


class ExecutionFieldResultsResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/execution/fields."""

    session_id: uuid.UUID
    status: str
    executed_at: str | None = None
    total: int = 0
    field_results: list[FieldExecutionResultSchema] = Field(default_factory=list)


class ExecutionSummaryResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/execution/summary."""

    session_id: uuid.UUID
    status: str
    executed_at: str | None = None
    summary: ExecutionSummarySchema = Field(default_factory=ExecutionSummarySchema)
    resume_attachment: ResumeAttachmentResultSchema = Field(
        default_factory=ResumeAttachmentResultSchema
    )
    submitted: bool = False
    notice: str = (
        "Application form fields have been populated for candidate review. "
        "External application was NOT submitted."
    )


def extract_inspection_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.3 inspection data stored inside diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("inspection")
    return raw if isinstance(raw, dict) else {}


def extract_execution_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.4 execution data stored inside diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("execution")
    return raw if isinstance(raw, dict) else {}


def extract_review_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.5 review data stored inside diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("review")
    return raw if isinstance(raw, dict) else {}


def extract_submission_meta_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.6 submission & confirmation data from diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("submission")
    return raw if isinstance(raw, dict) else {}


class UnansweredRequiredQuestionSchema(BaseModel):
    """Reference to a required screening or application question still lacking an answer."""

    field_key: str
    question_text: str
    question_type: str
    question_category: str


class ApplicationQuestionSchema(BaseModel):
    """Detected application/screening question with verified suggestion & candidate answer state."""

    field_key: str
    question_text: str
    field_type: str
    question_type: str
    question_category: str
    required: bool = False
    description: str | None = None
    placeholder: str | None = None
    options: list[FieldOptionSchema] = Field(default_factory=list)
    mapping_status: str = "unmapped"
    candidate_source: str | None = None
    suggested_answer: Any = None
    suggestion_source: str = "none"
    is_ai_generated: bool = False
    is_uncertain: bool = False
    suggestion_reason: str | None = None
    answer: Any = None
    answer_source: str = "none"
    confirmed: bool = False
    updated_at: str | None = None


class ReviewSummarySchema(BaseModel):
    """Aggregate completion metrics for Phase 27.5 missing answers and candidate review."""

    total_questions: int = 0
    required_questions_count: int = 0
    answered_count: int = 0
    confirmed_count: int = 0
    unanswered_required_count: int = 0
    unanswered_required_questions: list[UnansweredRequiredQuestionSchema] = Field(
        default_factory=list
    )
    all_required_answered: bool = False
    all_required_confirmed: bool = False
    ready_for_confirmation: bool = False
    submitted: bool = False


class ApplicationQuestionsResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/questions."""

    session_id: uuid.UUID
    status: str
    questions: list[ApplicationQuestionSchema] = Field(default_factory=list)
    summary: ReviewSummarySchema = Field(default_factory=ReviewSummarySchema)


class SuggestedAnswerItemSchema(BaseModel):
    """Verified candidate suggestion item for a question without fabricating answers."""

    field_key: str
    question_text: str
    question_type: str
    question_category: str
    required: bool = False
    suggested_answer: Any = None
    suggestion_source: str = "none"
    is_ai_generated: bool = False
    is_uncertain: bool = False
    suggestion_reason: str | None = None
    options: list[FieldOptionSchema] = Field(default_factory=list)


class SuggestedAnswersResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/suggested-answers."""

    session_id: uuid.UUID
    status: str
    suggestions: list[SuggestedAnswerItemSchema] = Field(default_factory=list)
    total_suggested: int = 0
    uncertain_count: int = 0


class AnswerSubmissionItem(BaseModel):
    """Single answer payload inside SaveAnswersRequest."""

    model_config = ConfigDict(extra="forbid")

    field_key: str = Field(..., min_length=1)
    answer: Any = None
    confirmed: bool | None = None


class SaveAnswersRequest(BaseModel):
    """Request body for POST /api/v1/autofill/{session_id}/answers."""

    model_config = ConfigDict(extra="forbid")

    answers: list[AnswerSubmissionItem] = Field(..., min_length=1)
    confirm_all_provided: bool = False


class UpdateSingleAnswerRequest(BaseModel):
    """Request body for PUT /api/v1/autofill/{session_id}/answers/{field_key}."""

    model_config = ConfigDict(extra="forbid")

    answer: Any = None
    confirmed: bool | None = None


class ConfirmAnswersRequest(BaseModel):
    """Optional request body for POST /api/v1/autofill/{session_id}/answers/confirm."""

    model_config = ConfigDict(extra="forbid")

    field_keys: list[str] | None = None
    confirm_all_answered: bool = True


class ReviewSummaryResponse(BaseModel):
    """Complete candidate review summary & saved draft answers (never submitted in Phase 27.5)."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    ats_provider: str
    target_url: str
    status: str
    reviewed_at: str | None = None
    draft_saved: bool = True
    submitted: bool = False
    notice: str = (
        "Candidate answers and review status have been saved as a draft. "
        "External application was NOT submitted."
    )
    summary: ReviewSummarySchema = Field(default_factory=ReviewSummarySchema)
    questions: list[ApplicationQuestionSchema] = Field(default_factory=list)


class ReadinessCheckItemSchema(BaseModel):
    """Single final-submission readiness gate result."""

    check: str
    passed: bool
    message: str
    severity: str = "blocking"


class SubmissionReadinessResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/readiness."""

    session_id: uuid.UUID
    status: str
    ready: bool = False
    checks: list[ReadinessCheckItemSchema] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checked_at: str | None = None


class SubmissionConfirmationStateSchema(BaseModel):
    """Explicit candidate confirmation telemetry bound to user & session."""

    confirmed: bool = False
    confirmation_id: str | None = None
    confirmed_at: str | None = None
    confirmed_by_user_id: str | None = None
    session_id: str | None = None
    expires_at: str | None = None
    confirmation_note: str | None = None
    invalidated_reason: str | None = None


class CandidateSubmissionSummarySchema(BaseModel):
    """Sanitized summary of verified candidate data being submitted."""

    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    education_count: int = 0
    experience_count: int = 0
    skills_count: int = 0


class RequiredFieldStatusItemSchema(BaseModel):
    """Status summary for a required external form field."""

    field_key: str
    label: str
    field_type: str
    populated: bool = False
    confirmed: bool = False
    source: str | None = None


class ConfirmSubmissionRequest(BaseModel):
    """Explicit final confirmation payload required prior to submission."""

    model_config = ConfigDict(extra="forbid")

    acknowledge_external_submission: bool = Field(
        ...,
        description=(
            "Must explicitly be True acknowledging live submission to external employer ATS."
        ),
    )
    reviewed_summary_acknowledged: bool = Field(
        ...,
        description=(
            "Must explicitly be True confirming all reviewed details and screening answers."
        ),
    )
    confirmation_note: str | None = Field(default=None, max_length=500)


class ConfirmSubmissionResponse(BaseModel):
    """Response for POST /api/v1/autofill/{session_id}/confirm-submission."""

    session_id: uuid.UUID
    status: str
    confirmed: bool
    confirmation_id: str
    confirmed_at: str
    confirmed_by_user_id: str
    expires_at: str
    notice: str = (
        "Final application submission has been explicitly confirmed. "
        "Trigger submission when ready to send to the external employer."
    )


class SubmitApplicationRequest(BaseModel):
    """Optional verification token payload when triggering confirmed external submission."""

    model_config = ConfigDict(extra="forbid")

    confirmation_id: str | None = Field(
        default=None,
        description=(
            "Optional confirmation_id from confirm-submission for strict replay/match check."
        ),
    )


class SubmissionResultResponse(BaseModel):
    """Response for POST /submit and GET /submission."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    ats_provider: str
    target_url: str
    status: str
    verification_status: str = "pending"
    submitted_verified: bool = False
    submitted_at: str | None = None
    confirmation_reference: str | None = None
    confirmation_url: str | None = None
    application_id: uuid.UUID | None = None
    evidence: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    manual_intervention_reason: str | None = None
    retry_allowed: bool = False
    message: str = ""


class SubmissionVerificationResponse(BaseModel):
    """Response for GET /api/v1/autofill/{session_id}/verification."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    status: str
    verification_status: str = "pending"
    submitted_verified: bool = False
    submitted_at: str | None = None
    confirmation_reference: str | None = None
    confirmation_url: str | None = None
    application_id: uuid.UUID | None = None
    evidence: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    manual_intervention_reason: str | None = None
    retry_allowed: bool = False


class FinalReviewResponse(BaseModel):
    """Comprehensive Phase 27.6 final review screen response before submission."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    company: str
    job_title: str
    ats_provider: str
    application_url: str
    status: str
    external_submission_warning: str
    candidate_summary: CandidateSubmissionSummarySchema = Field(
        default_factory=CandidateSubmissionSummarySchema
    )
    resume_attachment: ResumeAttachmentResultSchema = Field(
        default_factory=ResumeAttachmentResultSchema
    )
    required_fields: list[RequiredFieldStatusItemSchema] = Field(default_factory=list)
    screening_answers: list[ApplicationQuestionSchema] = Field(default_factory=list)
    readiness: SubmissionReadinessResponse
    confirmation: SubmissionConfirmationStateSchema = Field(
        default_factory=SubmissionConfirmationStateSchema
    )
    submission: SubmissionResultResponse | None = None


class AutofillSessionResponse(BaseModel):
    """Structured response detailing the prepared/inspected/executed autofill session."""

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

    # Phase 27.3 inspection & preview views
    form_detected: bool | None = None
    page_title: str | None = None
    inspected_at: str | None = None
    detected_fields: list[DetectedFormFieldSchema] = Field(default_factory=list)
    field_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    missing_required_fields: list[MissingFieldItemSchema] = Field(default_factory=list)
    uncertain_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    preview: AutofillPreviewSummarySchema | None = None

    # Phase 27.4 execution summary & results views
    executed_at: str | None = None
    execution_summary: ExecutionSummarySchema | None = None
    resume_attachment: ResumeAttachmentResultSchema | None = None
    execution_field_results: list[FieldExecutionResultSchema] = Field(default_factory=list)

    # Phase 27.5 screening questions & candidate review draft views
    reviewed_at: str | None = None
    review_summary: ReviewSummarySchema | None = None
    questions: list[ApplicationQuestionSchema] = Field(default_factory=list)

    # Phase 27.6 confirmation & verified submission views
    confirmation_state: SubmissionConfirmationStateSchema | None = None
    verification_status: str | None = None
    confirmation_reference: str | None = None
    submitted_at: str | None = None
    linked_application_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def populate_inspection_fields(self) -> AutofillSessionResponse:
        insp = extract_inspection_snapshot(self.diagnostic_metadata)
        if insp:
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

        exec_snap = extract_execution_snapshot(self.diagnostic_metadata)
        if exec_snap:
            self.executed_at = exec_snap.get("executed_at")
            if (
                "summary" in exec_snap
                and isinstance(exec_snap.get("summary"), dict)
                and self.execution_summary is None
            ):
                self.execution_summary = ExecutionSummarySchema.model_validate(exec_snap["summary"])
            if (
                "resume_attachment" in exec_snap
                and isinstance(exec_snap.get("resume_attachment"), dict)
                and self.resume_attachment is None
            ):
                self.resume_attachment = ResumeAttachmentResultSchema.model_validate(
                    exec_snap["resume_attachment"]
                )
            if "field_results" in exec_snap and not self.execution_field_results:
                self.execution_field_results = [
                    FieldExecutionResultSchema.model_validate(item)
                    for item in exec_snap.get("field_results", [])
                ]

        review_snap = extract_review_snapshot(self.diagnostic_metadata)
        if review_snap:
            self.reviewed_at = review_snap.get("reviewed_at")
            if (
                "summary" in review_snap
                and isinstance(review_snap.get("summary"), dict)
                and self.review_summary is None
            ):
                self.review_summary = ReviewSummarySchema.model_validate(review_snap["summary"])
            if "questions" in review_snap and not self.questions:
                self.questions = [
                    ApplicationQuestionSchema.model_validate(item)
                    for item in review_snap.get("questions", [])
                ]

        sub_snap = extract_submission_meta_snapshot(self.diagnostic_metadata)
        if sub_snap:
            self.verification_status = sub_snap.get("verification_status")
            self.confirmation_reference = sub_snap.get("confirmation_reference")
            self.submitted_at = sub_snap.get("submitted_at")
            raw_app_id = sub_snap.get("application_id")
            if raw_app_id:
                try:
                    self.linked_application_id = uuid.UUID(str(raw_app_id))
                except ValueError:
                    pass
            conf_raw = sub_snap.get("confirmation")
            if isinstance(conf_raw, dict) and self.confirmation_state is None:
                self.confirmation_state = SubmissionConfirmationStateSchema.model_validate(conf_raw)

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


class ActiveSessionBriefSchema(BaseModel):
    """Identifies the single currently active external application session, if any."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    opportunity_title: str | None = None
    status: str


class AutofillCapabilitiesResponse(BaseModel):
    """Runtime availability status for external browser automation vs guided preparation."""

    autofill_enabled: bool
    worker_configured: bool = False
    polling_worker_online: bool = False
    worker_mode: str = "manual"
    browser_automation_available: bool
    manual_preparation_available: bool = True
    single_application_only: bool = True
    supported_ats_providers: list[str] = Field(
        default_factory=lambda: ["greenhouse", "lever", "direct_career"]
    )
    allowed_ats_domains: list[str] = Field(default_factory=list)
    active_session: ActiveSessionBriefSchema | None = None
    reason: str


class PreparationMissingFieldSchema(BaseModel):
    """Actionable missing mandatory information detected during application preparation."""

    field_key: str
    label: str
    category: str
    required: bool = True
    hint: str


class ApplicationPreparePacketRequest(BaseModel):
    """Payload to start or resume a browser-free application preparation packet."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: uuid.UUID
    resume_id: uuid.UUID | None = None
    custom_answers: dict[str, str] = Field(default_factory=dict)
    save_application_draft: bool = True


class SavePreparationAnswersRequest(BaseModel):
    """Payload to store missing preparation answers or notes onto a prepared session."""

    model_config = ConfigDict(extra="forbid")

    answers: dict[str, str] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=2000)


class ApplicationPreparationPacketResponse(BaseModel):
    """Browser-free prepared application packet usable across all environments."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    opportunity_title: str
    opportunity_company: str
    status: str
    ats_provider: str
    ats_supported: bool
    browser_automation_available: bool
    manual_continue_required: bool
    guidance_message: str
    target_url: str
    normalized_payload: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    missing_mandatory_fields: list[PreparationMissingFieldSchema] = Field(default_factory=list)
    saved_answers: dict[str, str] = Field(default_factory=dict)
    preparation_notes: str | None = None
    resume_id: uuid.UUID | None = None
    resume_filename: str | None = None
    linked_application_id: uuid.UUID | None = None
    linked_application_status: str | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


class AutofillSessionListResponse(BaseModel):
    """List of autofill or application-preparation sessions owned by the candidate."""

    items: list[AutofillSessionResponse] = Field(default_factory=list)
    total: int = 0


class SingleApplicationApplyRequest(BaseModel):
    """Phase 36 request to start or resume a single-opportunity external application."""

    model_config = ConfigDict(extra="forbid")

    opportunity_id: uuid.UUID
    resume_id: uuid.UUID | None = None
    allow_direct_career: bool = True
    open_interactive: bool = True


class SingleApplicationAnswersRequest(BaseModel):
    """Phase 36 request to submit user-supplied missing fields/answers for filling."""

    model_config = ConfigDict(extra="forbid")

    answers: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=2000)


class VerifyPortalSubmissionRequest(BaseModel):
    """Phase 36 request to verify employer confirmation after user presses Submit on portal."""

    model_config = ConfigDict(extra="forbid")

    wait_seconds: float = Field(default=1.5, ge=0.0, le=10.0)


class SingleApplicationStateResponse(BaseModel):
    """Unified single-opportunity application workflow response (no batching)."""

    session_id: uuid.UUID
    opportunity_id: uuid.UUID
    opportunity_title: str
    opportunity_company: str
    target_url: str
    portal_provider: str
    session_status: str
    workflow_stage: str
    browser_automation_available: bool
    browser_automation_used: bool
    manual_continue_required: bool
    form_detected: bool = False
    detected_fields: list[DetectedFormFieldSchema] = Field(default_factory=list)
    field_mappings: list[FieldMappingItemSchema] = Field(default_factory=list)
    missing_mandatory_fields: list[PreparationMissingFieldSchema] = Field(default_factory=list)
    questions: list[ApplicationQuestionSchema] = Field(default_factory=list)
    saved_answers: dict[str, str] = Field(default_factory=dict)
    execution_summary: ExecutionSummarySchema | None = None
    resume_attachment: ResumeAttachmentResultSchema | None = None
    resume_filename: str | None = None
    linked_application_id: uuid.UUID | None = None
    linked_application_status: str | None = None
    verification_status: str | None = None
    confirmation_reference: str | None = None
    verification_evidence: list[str] = Field(default_factory=list)
    guidance_message: str
    worker_job_id: uuid.UUID | None = None
    worker_job_status: str | None = None
    worker_mode: str | None = None
    expires_at: datetime
    updated_at: datetime
