"""
Autofill Session Orchestration Service for Phase 27 (Phases 27.2, 27.3, 27.4 & 27.5).

Coordinates opportunity URL validation, ATS provider detection, candidate profile mapping,
Playwright browser inspection, automated form population (strictly without submission),
missing-question review & verified answer draft persistence, and idempotent session persistence.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import cache
from app.core.config import settings
from app.core.logging import get_logger
from app.models.autofill import AutofillSession
from app.models.candidate import CandidateProfile, Resume
from app.models.enums import ApplicationStatus, ATSProvider, AutofillSessionStatus
from app.models.opportunity import Opportunity
from app.models.tracking import Application, ApplicationStatusHistory
from app.models.user import User
from app.schemas.autofill import (
    ApplicationPreparationPacketResponse,
    ApplicationPreparePacketRequest,
    ApplicationQuestionSchema,
    ApplicationQuestionsResponse,
    AutofillCapabilitiesResponse,
    AutofillExecutionResponse,
    AutofillPrepareRequest,
    AutofillPreviewResponse,
    AutofillPreviewSummarySchema,
    AutofillSessionListResponse,
    AutofillSessionResponse,
    CandidateSubmissionSummarySchema,
    ConfirmAnswersRequest,
    ConfirmSubmissionRequest,
    ConfirmSubmissionResponse,
    DetectedFieldsResponse,
    DetectedFormFieldSchema,
    ExecutionFieldResultsResponse,
    ExecutionSummaryResponse,
    ExecutionSummarySchema,
    FieldExecutionResultSchema,
    FieldMappingItemSchema,
    FieldMappingsResponse,
    FinalReviewResponse,
    MissingFieldItemSchema,
    MissingFieldsResponse,
    PreparationMissingFieldSchema,
    ReadinessCheckItemSchema,
    RequiredFieldStatusItemSchema,
    ResumeAttachmentResultSchema,
    ReviewSummaryResponse,
    ReviewSummarySchema,
    SaveAnswersRequest,
    SavePreparationAnswersRequest,
    SubmissionConfirmationStateSchema,
    SubmissionReadinessResponse,
    SubmissionResultResponse,
    SubmissionVerificationResponse,
    SubmitApplicationRequest,
    SuggestedAnswerItemSchema,
    SuggestedAnswersResponse,
    UpdateSingleAnswerRequest,
    extract_execution_snapshot,
    extract_inspection_snapshot,
    extract_review_snapshot,
    extract_submission_meta_snapshot,
)
from app.services.autofill.browser_manager import open_secure_browser_session
from app.services.autofill.exceptions import (
    AccessRestrictedError,
    AnswerValidationError,
    AutofillDisabledError,
    AutofillSessionNotFoundError,
    AutofillStateError,
    BrowserAutomationError,
    CandidateProfileNotFoundError,
    FormInspectionError,
    InvalidURLError,
    OpportunityUnavailableError,
    ProhibitedDestinationError,
    ResumeNotFoundError,
    SubmissionConfirmationError,
    SubmissionReadinessError,
    UnsupportedProviderError,
)
from app.services.autofill.field_mapper import FieldMappingItem, map_form_fields_to_candidate
from app.services.autofill.form_detector import (
    DetectedFormField,
    FieldLocatorStrategy,
    FieldOption,
    detect_application_form_fields,
)
from app.services.autofill.form_filler import execute_form_fill
from app.services.autofill.payload_builder import build_normalized_autofill_payload
from app.services.autofill.provider_detector import detect_ats_provider
from app.services.autofill.question_service import (
    compute_review_status,
    extract_application_questions,
    is_answer_present,
    validate_and_normalize_answer,
)
from app.services.autofill.submission_service import (
    SubmissionVerificationStatus,
    compute_readiness_hash,
    execute_controlled_ats_submission,
    invalidate_submission_confirmation_on_diag,
    is_confirmation_active,
    validate_submission_readiness,
)
from app.services.autofill.url_validator import validate_external_application_url

logger = get_logger("autofill.session")


async def prepare_autofill_session(
    db: AsyncSession,
    user: User,
    request: AutofillPrepareRequest,
) -> AutofillSession:
    """
    Validate and prepare an application autofill session for the authenticated candidate.
    """
    if not settings.AUTOFILL_ENABLED:
        raise AutofillDisabledError(
            "External application autofill preparation is currently disabled in system settings."
        )

    # 1. Load CandidateProfile with relations
    profile_stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user.id)
        .options(
            selectinload(CandidateProfile.user),
            selectinload(CandidateProfile.skills),
            selectinload(CandidateProfile.educations),
            selectinload(CandidateProfile.experiences),
            selectinload(CandidateProfile.projects),
        )
    )
    profile_result = await db.execute(profile_stmt)
    profile = profile_result.scalar_one_or_none()
    if profile is None:
        raise CandidateProfileNotFoundError(
            "Candidate profile not found. Please initialize your candidate profile "
            "before preparing an application."
        )

    # 2. Load Opportunity
    opp_stmt = select(Opportunity).where(Opportunity.id == request.opportunity_id)
    opp_result = await db.execute(opp_stmt)
    opp = opp_result.scalar_one_or_none()
    if opp is None:
        raise OpportunityUnavailableError(f"Opportunity '{request.opportunity_id}' not found.")
    if not opp.is_active:
        raise OpportunityUnavailableError(
            f"Opportunity '{opp.title}' is inactive and cannot be applied to."
        )
    if not opp.job_url:
        raise OpportunityUnavailableError(
            f"Opportunity '{opp.title}' does not have a registered external application URL."
        )

    # 3. Validate URL defensively
    canonical_url, verified_ips = validate_external_application_url(opp.job_url)

    # 4. Detect ATS provider
    detection = detect_ats_provider(canonical_url)
    if not detection.is_supported or detection.provider == ATSProvider.UNSUPPORTED:
        raise UnsupportedProviderError(
            f"The application URL '{canonical_url}' does not belong to a supported "
            "ATS provider (Greenhouse or Lever)."
        )

    # 5. Resolve Resume with ownership verification
    resume: Resume | None = None
    if request.resume_id is not None:
        resume_stmt = select(Resume).where(
            Resume.id == request.resume_id,
            Resume.candidate_profile_id == profile.id,
        )
        resume_result = await db.execute(resume_stmt)
        resume = resume_result.scalar_one_or_none()
        if resume is None:
            raise ResumeNotFoundError(
                f"Resume '{request.resume_id}' not found or does not belong to your "
                "candidate profile."
            )
    else:
        default_resume_stmt = (
            select(Resume)
            .where(
                Resume.candidate_profile_id == profile.id,
                Resume.is_active.is_(True),
            )
            .order_by(Resume.created_at.desc())
            .limit(1)
        )
        default_resume_res = await db.execute(default_resume_stmt)
        resume = default_resume_res.scalar_one_or_none()

    # 6. Build normalized payload
    norm_payload, missing_fields = build_normalized_autofill_payload(profile, resume)

    now = datetime.now(UTC)
    timeout_minutes = max(5, settings.AUTOFILL_SESSION_TIMEOUT_MINUTES)
    expires_at = now + timedelta(minutes=timeout_minutes)

    # 7. Check for compatible existing active session (Idempotency policy)
    existing_stmt = (
        select(AutofillSession)
        .where(
            AutofillSession.candidate_profile_id == profile.id,
            AutofillSession.opportunity_id == opp.id,
            AutofillSession.status.in_(
                [
                    AutofillSessionStatus.PREPARATION_PENDING.value,
                    AutofillSessionStatus.DATA_MAPPED.value,
                    AutofillSessionStatus.CANDIDATE_REVIEW.value,
                ]
            ),
            AutofillSession.expires_at > now,
        )
        .order_by(AutofillSession.created_at.desc())
    )
    existing_result = await db.execute(existing_stmt)
    existing_session = existing_result.scalars().first()

    if existing_session is not None and existing_session.target_url == canonical_url:
        existing_session.normalized_payload = norm_payload
        existing_session.missing_fields = missing_fields
        existing_session.resume_id = resume.id if resume else None
        existing_session.expires_at = expires_at
        existing_session.updated_at = now
        await db.commit()
        await db.refresh(existing_session)
        return existing_session

    # 8. Create fresh session
    diag_meta = {
        "verified_ips": verified_ips,
        "board_slug": detection.board_slug,
        "external_job_id": detection.external_job_id,
        "is_direct_apply_page": detection.is_direct_apply_page,
    }

    session = AutofillSession(
        candidate_profile_id=profile.id,
        opportunity_id=opp.id,
        resume_id=resume.id if resume else None,
        ats_provider=detection.provider.value,
        target_url=canonical_url,
        status=AutofillSessionStatus.DATA_MAPPED.value,
        normalized_payload=norm_payload,
        missing_fields=missing_fields,
        diagnostic_metadata=diag_meta,
        expires_at=expires_at,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


async def get_autofill_session_by_id(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> AutofillSession:
    """Retrieve an autofill session ensuring candidate ownership."""
    stmt = (
        select(AutofillSession)
        .join(CandidateProfile, AutofillSession.candidate_profile_id == CandidateProfile.id)
        .where(
            AutofillSession.id == session_id,
            CandidateProfile.user_id == user.id,
        )
    )
    result = await db.execute(stmt)
    session = result.scalar_one_or_none()
    if session is None:
        raise AutofillSessionNotFoundError(f"Autofill session '{session_id}' not found.")
    return session


async def cancel_autofill_session(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> AutofillSession:
    """Cancel an active autofill session and invalidate any pending confirmation."""
    session = await get_autofill_session_by_id(db, session_id, user)
    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Cannot cancel an already verified submitted session.")
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError(
            "Cannot cancel while active browser automation or submission is in progress."
        )
    if session.status == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value:
        raise AutofillStateError(
            "Cannot cancel a session with an ambiguous external submission outcome; "
            "verify externally first."
        )
    diag = dict(session.diagnostic_metadata or {})
    invalidate_submission_confirmation_on_diag(diag)
    session.diagnostic_metadata = diag
    session.status = AutofillSessionStatus.CANCELLED.value
    session.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(session)
    return session


async def inspect_autofill_session(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    *,
    headless: bool | None = None,
    resolve_dns: bool = True,
) -> AutofillSession:
    """
    Launch isolated Playwright inspection for an existing autofill session:
    1. Verify feature flag, ownership, non-cancelled, and non-expired status.
    2. Re-validate target_url against SSRF & ATS allowlist protections.
    3. Open page via SecureBrowserSession, detect form fields, and map candidate payload.
    4. Persist inspection results & preview to diagnostic_metadata and set CANDIDATE_REVIEW.
    5. Never submit any external form automatically.
    """
    if not settings.AUTOFILL_ENABLED:
        raise AutofillDisabledError(
            "External application autofill inspection is currently disabled in system settings."
        )

    session = await get_autofill_session_by_id(db, session_id, user)

    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled autofill session cannot be inspected.")
    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Submitted autofill session cannot be re-inspected.")
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError(
            "Autofill inspection or execution is already in progress for this session."
        )

    now = datetime.now(UTC)
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        raise AutofillStateError(
            "Autofill session has expired. Please prepare a fresh application session."
        )

    # Re-validate target URL defensively before launching browser
    canonical_url, verified_ips = validate_external_application_url(
        session.target_url,
        resolve_dns=resolve_dns,
    )

    session.status = AutofillSessionStatus.ASSISTANT_LAUNCHED.value
    session.updated_at = now
    await db.commit()

    try:
        async with open_secure_browser_session(
            headless=headless,
            resolve_dns=resolve_dns,
        ) as browser_session:
            snapshot = await browser_session.navigate(canonical_url)
            detection = await detect_application_form_fields(
                browser_session,
                ats_provider=session.ats_provider,
                page_url=snapshot.final_url,
                page_title=snapshot.page_title,
                resolve_dns=resolve_dns,
            )
    except AccessRestrictedError as exc:
        diag = dict(session.diagnostic_metadata or {})
        diag["inspection"] = {
            "inspected_at": datetime.now(UTC).isoformat(),
            "status": "restricted",
            "form_detected": False,
            "captcha_detected": "captcha" in exc.message.lower() or "human" in exc.message.lower(),
            "auth_required": "sign-in" in exc.message.lower() or "auth" in exc.message.lower(),
            "error_summary": exc.message,
        }
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        session.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(session)
        raise
    except (
        FormInspectionError,
        BrowserAutomationError,
        InvalidURLError,
        ProhibitedDestinationError,
        UnsupportedProviderError,
    ) as exc:
        diag = dict(session.diagnostic_metadata or {})
        diag["inspection"] = {
            "inspected_at": datetime.now(UTC).isoformat(),
            "status": "failed",
            "form_detected": False,
            "error_summary": exc.message,
        }
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.FAILED.value
        session.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(session)
        raise

    # Map detected fields against verified candidate payload
    mapping_result = map_form_fields_to_candidate(
        detection.fields,
        session.normalized_payload or {},
    )

    preview_summary = {
        "total_detected_fields": mapping_result.total_detected_fields,
        "mapped_count": mapping_result.mapped_count,
        "uncertain_count": mapping_result.uncertain_count,
        "missing_required_count": mapping_result.missing_required_count,
        "unmapped_count": mapping_result.unmapped_count,
        "ready_for_review": mapping_result.ready_for_review,
    }

    diag = dict(session.diagnostic_metadata or {})
    diag["verified_ips"] = verified_ips
    diag["inspection"] = {
        "inspected_at": datetime.now(UTC).isoformat(),
        "status": "completed",
        "page_url": detection.page_url,
        "page_title": detection.page_title,
        "form_detected": detection.form_detected,
        "form_action": detection.form_action,
        "notes": detection.notes,
        "detected_fields": [f.to_dict() for f in detection.fields],
        "field_mappings": [m.to_dict() for m in mapping_result.mappings],
        "missing_required_fields": [m.to_dict() for m in mapping_result.missing_required_fields],
        "uncertain_mappings": [m.to_dict() for m in mapping_result.uncertain_mappings],
        "preview": preview_summary,
    }

    session.diagnostic_metadata = diag
    # Preserve base profile missing keys plus detected form missing required keys
    existing_missing = list(session.missing_fields or [])
    for m_item in mapping_result.missing_required_fields:
        marker = f"form:{m_item.field_key}"
        if marker not in existing_missing:
            existing_missing.append(marker)
    session.missing_fields = existing_missing

    # Refresh Phase 27.5 application questions & review draft state non-destructively
    _sync_review_snapshot_on_diag(
        diag,
        detected_fields=detection.fields,
        field_mappings=mapping_result.mappings,
        normalized_payload=session.normalized_payload or {},
        preserve_existing=True,
    )
    invalidate_submission_confirmation_on_diag(diag)
    session.diagnostic_metadata = diag

    session.status = AutofillSessionStatus.CANDIDATE_REVIEW.value
    session.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(session)

    logger.info(
        "[autofill.session] Inspected %s (%s): fields=%d mapped=%d uncertain=%d missing_req=%d",
        session.id,
        session.ats_provider,
        mapping_result.total_detected_fields,
        mapping_result.mapped_count,
        mapping_result.uncertain_count,
        mapping_result.missing_required_count,
    )
    return session


def _hydrate_detected_fields(raw_list: list[dict[str, Any]]) -> list[DetectedFormField]:
    """Reconstruct DetectedFormField dataclasses from persisted inspection JSON."""
    hydrated: list[DetectedFormField] = []
    for item in raw_list:
        options = [
            FieldOption(value=str(o.get("value", "")), label=str(o.get("label", "")))
            for o in (item.get("options") or [])
            if isinstance(o, dict)
        ]
        raw_strat = item.get("locator_strategy")
        strat = (
            FieldLocatorStrategy(
                strategy=str(raw_strat.get("strategy", "label")),
                value=str(raw_strat.get("value", "")),
                fallback_selectors=list(raw_strat.get("fallback_selectors") or []),
            )
            if isinstance(raw_strat, dict)
            else None
        )
        hydrated.append(
            DetectedFormField(
                field_key=str(item.get("field_key", "")),
                field_type=str(item.get("field_type", "text")),
                label=str(item.get("label", "")),
                accessible_name=str(item.get("accessible_name", "")),
                required=bool(item.get("required", False)),
                name_attr=item.get("name_attr"),
                id_attr=item.get("id_attr"),
                autocomplete=item.get("autocomplete"),
                placeholder=item.get("placeholder"),
                description=item.get("description"),
                options=options,
                accept=item.get("accept"),
                locator_strategy=strat,
            )
        )
    return hydrated


def _hydrate_field_mappings(raw_list: list[dict[str, Any]]) -> list[FieldMappingItem]:
    """Reconstruct FieldMappingItem dataclasses from persisted inspection JSON."""
    hydrated: list[FieldMappingItem] = []
    for item in raw_list:
        hydrated.append(
            FieldMappingItem(
                field_key=str(item.get("field_key", "")),
                label=str(item.get("label", "")),
                field_type=str(item.get("field_type", "text")),
                required=bool(item.get("required", False)),
                candidate_source=item.get("candidate_source"),
                mapped_value=item.get("mapped_value"),
                confidence=str(item.get("confidence", "none")),
                mapping_status=str(item.get("mapping_status", "unmapped")),
                requires_review=bool(item.get("requires_review", False)),
                reason=item.get("reason"),
            )
        )
    return hydrated


async def execute_autofill_session(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    *,
    overwrite_existing: bool = False,
    force: bool = False,
    headless: bool | None = None,
    resolve_dns: bool = True,
    upload_dir: str | None = None,
) -> AutofillSession:
    """
    Execute Phase 27.4 automated form population for an already inspected autofill session.

    Guarantees:
    - Enforces AUTOFILL_ENABLED, session ownership, non-cancelled, non-expired, and inspected state.
    - Prevents concurrent duplicate executions (409 Conflict when ASSISTANT_LAUNCHED).
    - Handles repeated execution idempotently when already FIELDS_POPULATED unless force=True.
    - Re-validates destination URL and checks access barriers prior to populating fields.
    - Resolves resume strictly from authorized storage with candidate ownership check.
    - NEVER clicks Submit or triggers final application submission.
    """
    if not settings.AUTOFILL_ENABLED:
        raise AutofillDisabledError(
            "External application autofill execution is currently disabled in system settings."
        )

    session = await get_autofill_session_by_id(db, session_id, user)

    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled autofill session cannot be executed.")
    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Submitted autofill session cannot be re-executed.")
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError(
            "Autofill execution or inspection is already in progress for this session."
        )

    now = datetime.now(UTC)
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        raise AutofillStateError(
            "Autofill session has expired. Please prepare a fresh application session."
        )

    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    if not insp or not insp.get("detected_fields"):
        raise AutofillStateError(
            "Autofill session must be inspected and have detected form fields before execution."
        )

    # Idempotent return for repeated calls when already populated (unless force=True)
    existing_exec = extract_execution_snapshot(session.diagnostic_metadata)
    if (
        session.status == AutofillSessionStatus.FIELDS_POPULATED.value
        and existing_exec
        and not force
    ):
        return session

    # Resolve authorized Resume belonging exclusively to this session's candidate profile
    resume: Resume | None = None
    if session.resume_id is not None:
        res_stmt = select(Resume).where(
            Resume.id == session.resume_id,
            Resume.candidate_profile_id == session.candidate_profile_id,
        )
        res_query = await db.execute(res_stmt)
        resume = res_query.scalar_one_or_none()
        if resume is None:
            raise ResumeNotFoundError(
                "Attached resume could not be found or is not owned by your candidate profile."
            )

    target_page_url = str(insp.get("page_url") or session.target_url)
    canonical_url, verified_ips = validate_external_application_url(
        target_page_url,
        resolve_dns=resolve_dns,
    )

    detected_fields = _hydrate_detected_fields(list(insp.get("detected_fields") or []))
    field_mappings = _hydrate_field_mappings(list(insp.get("field_mappings") or []))

    session.status = AutofillSessionStatus.ASSISTANT_LAUNCHED.value
    session.updated_at = now
    await db.commit()

    try:
        async with open_secure_browser_session(
            headless=headless,
            resolve_dns=resolve_dns,
        ) as browser_session:
            snapshot = await browser_session.navigate(canonical_url)
            exec_result = await execute_form_fill(
                browser_session.page,
                detected_fields=detected_fields,
                field_mappings=field_mappings,
                resume=resume,
                candidate_profile_id=session.candidate_profile_id,
                overwrite_existing=overwrite_existing,
                upload_dir=upload_dir,
            )
    except AccessRestrictedError as exc:
        diag = dict(session.diagnostic_metadata or {})
        diag["execution"] = {
            "executed_at": datetime.now(UTC).isoformat(),
            "status": "restricted",
            "submitted": False,
            "error_summary": exc.message,
        }
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        session.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(session)
        raise
    except (
        FormInspectionError,
        BrowserAutomationError,
        InvalidURLError,
        ProhibitedDestinationError,
        UnsupportedProviderError,
    ) as exc:
        diag = dict(session.diagnostic_metadata or {})
        diag["execution"] = {
            "executed_at": datetime.now(UTC).isoformat(),
            "status": "failed",
            "submitted": False,
            "error_summary": exc.message,
        }
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.FAILED.value
        session.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(session)
        raise

    # Respect cancellation if user cancelled while Playwright run was in progress
    await db.refresh(session)
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Autofill session was cancelled during execution.")

    diag = dict(session.diagnostic_metadata or {})
    diag["verified_ips"] = verified_ips
    diag["execution"] = {
        "executed_at": datetime.now(UTC).isoformat(),
        "status": "completed",
        "page_url": snapshot.final_url,
        "page_title": snapshot.page_title,
        "summary": exec_result.to_summary_dict(),
        "resume_attachment": exec_result.resume_attachment.to_dict(),
        "field_results": [r.to_dict() for r in exec_result.field_results],
        "submitted": False,
        "notice": (
            "Application form fields have been populated for candidate review. "
            "External application was NOT submitted."
        ),
    }

    session.diagnostic_metadata = diag
    # Refresh Phase 27.5 questions using execution results while keeping candidate answers
    _sync_review_snapshot_on_diag(
        diag,
        detected_fields=detected_fields,
        field_mappings=field_mappings,
        normalized_payload=session.normalized_payload or {},
        execution_results=[r.to_dict() for r in exec_result.field_results],
        preserve_existing=True,
    )
    invalidate_submission_confirmation_on_diag(diag)
    session.diagnostic_metadata = diag
    session.status = AutofillSessionStatus.FIELDS_POPULATED.value
    session.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(session)

    logger.info(
        "[autofill.session] Fill %s (%s): filled=%d verified=%d skipped=%d failed=%d resume=%s",
        session.id,
        session.ats_provider,
        exec_result.filled_count,
        exec_result.verified_count,
        exec_result.skipped_count,
        exec_result.failed_count,
        exec_result.resume_attachment.status,
    )
    return session


def build_detected_fields_response(session: AutofillSession) -> DetectedFieldsResponse:
    """Build DetectedFieldsResponse from a persisted AutofillSession."""
    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    fields = [
        DetectedFormFieldSchema.model_validate(item) for item in insp.get("detected_fields", [])
    ]
    return DetectedFieldsResponse(
        session_id=session.id,
        ats_provider=session.ats_provider,
        target_url=session.target_url,
        status=session.status,
        form_detected=bool(insp.get("form_detected", False)),
        page_title=insp.get("page_title"),
        inspected_at=insp.get("inspected_at"),
        fields=fields,
        total=len(fields),
        notes=list(insp.get("notes") or []),
    )


def build_field_mappings_response(session: AutofillSession) -> FieldMappingsResponse:
    """Build FieldMappingsResponse from a persisted AutofillSession."""
    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    mappings = [
        FieldMappingItemSchema.model_validate(item) for item in insp.get("field_mappings", [])
    ]
    uncertain = [
        FieldMappingItemSchema.model_validate(item) for item in insp.get("uncertain_mappings", [])
    ]
    preview: dict[str, Any] = insp.get("preview") or {}
    return FieldMappingsResponse(
        session_id=session.id,
        ats_provider=session.ats_provider,
        status=session.status,
        inspected_at=insp.get("inspected_at"),
        mappings=mappings,
        uncertain_mappings=uncertain,
        mapped_count=int(preview.get("mapped_count", 0)),
        uncertain_count=int(preview.get("uncertain_count", len(uncertain))),
    )


def build_missing_fields_response(session: AutofillSession) -> MissingFieldsResponse:
    """Build MissingFieldsResponse from a persisted AutofillSession."""
    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    missing_req = [
        MissingFieldItemSchema.model_validate(item)
        for item in insp.get("missing_required_fields", [])
    ]
    profile_missing = [
        str(m) for m in (session.missing_fields or []) if not str(m).startswith("form:")
    ]
    return MissingFieldsResponse(
        session_id=session.id,
        status=session.status,
        missing_required_fields=missing_req,
        profile_missing_fields=profile_missing,
        total_missing_required=len(missing_req),
    )


def build_autofill_preview_response(session: AutofillSession) -> AutofillPreviewResponse:
    """Build AutofillPreviewResponse from a persisted AutofillSession."""
    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    detected = [
        DetectedFormFieldSchema.model_validate(item) for item in insp.get("detected_fields", [])
    ]
    mappings = [
        FieldMappingItemSchema.model_validate(item) for item in insp.get("field_mappings", [])
    ]
    uncertain = [
        FieldMappingItemSchema.model_validate(item) for item in insp.get("uncertain_mappings", [])
    ]
    missing_req = [
        MissingFieldItemSchema.model_validate(item)
        for item in insp.get("missing_required_fields", [])
    ]
    raw_preview = insp.get("preview")
    summary = (
        AutofillPreviewSummarySchema.model_validate(raw_preview)
        if isinstance(raw_preview, dict)
        else AutofillPreviewSummarySchema()
    )
    return AutofillPreviewResponse(
        session_id=session.id,
        opportunity_id=session.opportunity_id,
        ats_provider=session.ats_provider,
        target_url=session.target_url,
        page_url=insp.get("page_url") or session.target_url,
        page_title=insp.get("page_title"),
        status=session.status,
        form_detected=bool(insp.get("form_detected", False)),
        inspected_at=insp.get("inspected_at"),
        detected_fields=detected,
        field_mappings=mappings,
        uncertain_mappings=uncertain,
        missing_required_fields=missing_req,
        summary=summary,
        notes=list(insp.get("notes") or []),
        expires_at=session.expires_at,
    )


def build_autofill_execution_response(session: AutofillSession) -> AutofillExecutionResponse:
    """Build AutofillExecutionResponse from a persisted AutofillSession."""
    exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
    raw_summary = exec_snap.get("summary")
    summary = (
        ExecutionSummarySchema.model_validate(raw_summary)
        if isinstance(raw_summary, dict)
        else ExecutionSummarySchema()
    )
    raw_att = exec_snap.get("resume_attachment")
    attachment = (
        ResumeAttachmentResultSchema.model_validate(raw_att)
        if isinstance(raw_att, dict)
        else ResumeAttachmentResultSchema()
    )
    results = [
        FieldExecutionResultSchema.model_validate(item)
        for item in exec_snap.get("field_results", [])
    ]
    return AutofillExecutionResponse(
        session_id=session.id,
        opportunity_id=session.opportunity_id,
        ats_provider=session.ats_provider,
        target_url=session.target_url,
        page_url=exec_snap.get("page_url") or session.target_url,
        status=session.status,
        executed_at=exec_snap.get("executed_at"),
        summary=summary,
        resume_attachment=attachment,
        field_results=results,
        submitted=False,
        notice=str(
            exec_snap.get("notice")
            or (
                "Application form fields have been populated for candidate review. "
                "External application was NOT submitted."
            )
        ),
    )


def build_execution_field_results_response(
    session: AutofillSession,
) -> ExecutionFieldResultsResponse:
    """Build ExecutionFieldResultsResponse from a persisted AutofillSession."""
    exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
    results = [
        FieldExecutionResultSchema.model_validate(item)
        for item in exec_snap.get("field_results", [])
    ]
    return ExecutionFieldResultsResponse(
        session_id=session.id,
        status=session.status,
        executed_at=exec_snap.get("executed_at"),
        total=len(results),
        field_results=results,
    )


def build_execution_summary_response(session: AutofillSession) -> ExecutionSummaryResponse:
    """Build ExecutionSummaryResponse from a persisted AutofillSession."""
    exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
    raw_summary = exec_snap.get("summary")
    summary = (
        ExecutionSummarySchema.model_validate(raw_summary)
        if isinstance(raw_summary, dict)
        else ExecutionSummarySchema()
    )
    raw_att = exec_snap.get("resume_attachment")
    attachment = (
        ResumeAttachmentResultSchema.model_validate(raw_att)
        if isinstance(raw_att, dict)
        else ResumeAttachmentResultSchema()
    )
    return ExecutionSummaryResponse(
        session_id=session.id,
        status=session.status,
        executed_at=exec_snap.get("executed_at"),
        summary=summary,
        resume_attachment=attachment,
        submitted=False,
        notice=str(
            exec_snap.get("notice")
            or (
                "Application form fields have been populated for candidate review. "
                "External application was NOT submitted."
            )
        ),
    )


def _sync_review_snapshot_on_diag(
    diag: dict[str, Any],
    *,
    detected_fields: list[DetectedFormField],
    field_mappings: list[FieldMappingItem],
    normalized_payload: dict[str, Any],
    execution_results: list[dict[str, Any]] | None = None,
    preserve_existing: bool = True,
) -> dict[str, Any]:
    """Derive and store Phase 27.5 review questions and summary inside diag['review']."""
    prev_review = diag.get("review") if isinstance(diag.get("review"), dict) else {}
    existing_questions = (
        prev_review.get("questions")
        if preserve_existing and isinstance(prev_review.get("questions"), list)
        else None
    )
    questions = [
        q.to_dict()
        for q in extract_application_questions(
            detected_fields,
            field_mappings,
            normalized_payload,
            execution_results=execution_results,
            existing_questions=existing_questions,
        )
    ]
    summary = compute_review_status(questions)
    review_snap = {
        "reviewed_at": prev_review.get("reviewed_at"),
        "draft_saved": True,
        "submitted": False,
        "notice": (
            "Candidate answers and review status have been saved as a draft. "
            "External application was NOT submitted."
        ),
        "questions": questions,
        "summary": summary,
    }
    diag["review"] = review_snap
    return review_snap


def _ensure_session_questions_loaded(
    session: AutofillSession,
) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    """Read persisted Phase 27.5 questions from diagnostic_metadata or compute from inspection."""
    review_snap = extract_review_snapshot(session.diagnostic_metadata)
    if review_snap and isinstance(review_snap.get("questions"), list):
        questions = [dict(q) for q in review_snap["questions"] if isinstance(q, dict)]
        summary = compute_review_status(questions)
        return questions, summary, review_snap.get("reviewed_at")

    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    if not insp or not insp.get("detected_fields"):
        return [], compute_review_status([]), None

    detected = _hydrate_detected_fields(insp.get("detected_fields") or [])
    mappings = _hydrate_field_mappings(insp.get("field_mappings") or [])
    exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
    exec_results = exec_snap.get("field_results") if exec_snap else None
    questions = [
        q.to_dict()
        for q in extract_application_questions(
            detected,
            mappings,
            session.normalized_payload or {},
            execution_results=exec_results,
        )
    ]
    return questions, compute_review_status(questions), None


def _ensure_review_session_mutable(session: AutofillSession) -> list[dict[str, Any]]:
    """Verify session can accept candidate review answers and return its hydrated question list."""
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled autofill session cannot be updated.")
    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Submitted autofill session cannot be modified.")
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError(
            "Autofill inspection or execution is currently in progress for this session."
        )

    now = datetime.now(UTC)
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        raise AutofillStateError(
            "Autofill session has expired. Please prepare a fresh application session."
        )

    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    if not insp or not insp.get("detected_fields"):
        raise AutofillStateError(
            "Autofill session must be inspected before collecting application answers."
        )

    questions, _, _ = _ensure_session_questions_loaded(session)
    return questions


def _persist_review_questions(
    session: AutofillSession,
    questions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Update diagnostic_metadata['review'] on session without marking submitted."""
    now_iso = datetime.now(UTC).isoformat()
    summary = compute_review_status(questions)
    diag = dict(session.diagnostic_metadata or {})
    diag["review"] = {
        "reviewed_at": now_iso,
        "draft_saved": True,
        "submitted": False,
        "notice": (
            "Candidate answers and review status have been saved as a draft. "
            "External application was NOT submitted."
        ),
        "questions": questions,
        "summary": summary,
    }
    invalidate_submission_confirmation_on_diag(diag)
    if session.status == AutofillSessionStatus.AWAITING_CONFIRMATION.value:
        has_exec = bool(extract_execution_snapshot(diag))
        session.status = (
            AutofillSessionStatus.FIELDS_POPULATED.value
            if has_exec
            else AutofillSessionStatus.CANDIDATE_REVIEW.value
        )
    session.diagnostic_metadata = diag
    session.updated_at = datetime.now(UTC)
    return summary


async def get_session_questions(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> AutofillSession:
    """Ensure ownership and initialize persisted Phase 27.5 questions if inspection exists."""
    session = await get_autofill_session_by_id(db, session_id, user)
    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    existing_review = extract_review_snapshot(session.diagnostic_metadata)
    if insp and insp.get("detected_fields") and not existing_review:
        diag = dict(session.diagnostic_metadata or {})
        exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
        _sync_review_snapshot_on_diag(
            diag,
            detected_fields=_hydrate_detected_fields(insp.get("detected_fields") or []),
            field_mappings=_hydrate_field_mappings(insp.get("field_mappings") or []),
            normalized_payload=session.normalized_payload or {},
            execution_results=exec_snap.get("field_results") if exec_snap else None,
            preserve_existing=True,
        )
        session.diagnostic_metadata = diag
        session.updated_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(session)
    return session


async def _apply_answer_updates(
    db: AsyncSession,
    session: AutofillSession,
    questions: list[dict[str, Any]],
    updates: list[tuple[str, Any, bool | None]],
    *,
    confirm_all_provided: bool = False,
) -> AutofillSession:
    """Validate and apply one or more candidate answer updates onto a session."""
    by_key = {str(q.get("field_key")): q for q in questions}
    now_iso = datetime.now(UTC).isoformat()

    # Validate unknown keys and values before mutating any state
    validated_entries: list[tuple[dict[str, Any], Any, bool]] = []
    field_errors: dict[str, str] = {}

    for field_key, raw_answer, req_confirmed in updates:
        question = by_key.get(field_key)
        if question is None:
            field_errors[field_key] = f"Unknown application question key '{field_key}'."
            continue
        try:
            normalized = validate_and_normalize_answer(
                question,
                raw_answer,
                require_if_required=bool(question.get("required", False)),
            )
        except AnswerValidationError as exc:
            field_errors.update(exc.field_errors or {field_key: exc.message})
            continue

        should_confirm = req_confirmed if req_confirmed is not None else confirm_all_provided
        if should_confirm and not is_answer_present(normalized):
            field_errors[field_key] = "Cannot confirm an empty answer."
            continue

        validated_entries.append((question, normalized, should_confirm))

    if field_errors:
        first_msg = next(iter(field_errors.values()))
        raise AnswerValidationError(
            f"Validation failed for application answer(s): {first_msg}",
            field_errors=field_errors,
        )

    for question, normalized, should_confirm in validated_entries:
        suggested = question.get("suggested_answer")
        prev_source = question.get("answer_source")
        if normalized is None or (isinstance(normalized, str) and not normalized.strip()):
            question["answer"] = None
            question["answer_source"] = "none"
            question["confirmed"] = False
        else:
            question["answer"] = normalized
            if (
                suggested is not None
                and normalized == suggested
                and prev_source != "candidate_provided"
            ):
                question["answer_source"] = "profile_suggested"
            else:
                question["answer_source"] = "candidate_provided"
                question["is_uncertain"] = False
            question["confirmed"] = bool(should_confirm)
        question["updated_at"] = now_iso

    _persist_review_questions(session, questions)
    await db.commit()
    await db.refresh(session)
    return session


async def save_session_answers(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: SaveAnswersRequest,
) -> AutofillSession:
    """Validate and save a batch of candidate-provided or edited answers (draft only)."""
    session = await get_autofill_session_by_id(db, session_id, user)
    questions = _ensure_review_session_mutable(session)
    updates = [(item.field_key, item.answer, item.confirmed) for item in request.answers]
    return await _apply_answer_updates(
        db,
        session,
        questions,
        updates,
        confirm_all_provided=request.confirm_all_provided,
    )


async def update_single_session_answer(
    db: AsyncSession,
    session_id: uuid.UUID,
    field_key: str,
    user: User,
    request: UpdateSingleAnswerRequest,
) -> AutofillSession:
    """Validate and update a single question's answer/confirmation (draft only)."""
    session = await get_autofill_session_by_id(db, session_id, user)
    questions = _ensure_review_session_mutable(session)
    return await _apply_answer_updates(
        db,
        session,
        questions,
        [(field_key, request.answer, request.confirmed)],
        confirm_all_provided=False,
    )


async def confirm_session_answers(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: ConfirmAnswersRequest | None = None,
) -> AutofillSession:
    """
    Confirm reviewed answers for a session without triggering application submission.
    Validates all answered targets (and ensures all required questions are answered when
    confirming the full review draft).
    """
    session = await get_autofill_session_by_id(db, session_id, user)
    questions = _ensure_review_session_mutable(session)
    req = request or ConfirmAnswersRequest()
    by_key = {str(q.get("field_key")): q for q in questions}
    now_iso = datetime.now(UTC).isoformat()

    if req.field_keys is not None:
        if not req.field_keys:
            raise AnswerValidationError(
                "At least one field_key must be provided when confirming specific answers.",
                field_errors={"field_keys": "field_keys cannot be empty."},
            )
        field_errors: dict[str, str] = {}
        targets: list[dict[str, Any]] = []
        for fk in req.field_keys:
            q = by_key.get(fk)
            if q is None:
                field_errors[fk] = f"Unknown application question key '{fk}'."
                continue
            if not is_answer_present(q.get("answer")):
                field_errors[fk] = f"Question '{q.get('question_text')}' has no answer to confirm."
                continue
            try:
                validate_and_normalize_answer(q, q.get("answer"), require_if_required=True)
            except AnswerValidationError as exc:
                field_errors.update(exc.field_errors or {fk: exc.message})
                continue
            targets.append(q)

        if field_errors:
            first_msg = next(iter(field_errors.values()))
            raise AnswerValidationError(
                f"Cannot confirm answers: {first_msg}",
                field_errors=field_errors,
            )

        for q in targets:
            q["confirmed"] = True
            q["updated_at"] = now_iso
    else:
        summary_before = compute_review_status(questions)
        if summary_before["unanswered_required_count"] > 0:
            missing_items = summary_before["unanswered_required_questions"]
            field_errors = {
                str(m["field_key"]): (
                    f"Required question '{m['question_text']}' must be answered first."
                )
                for m in missing_items
            }
            raise AnswerValidationError(
                f"Cannot confirm review: {len(missing_items)} required question(s) remain empty.",
                field_errors=field_errors,
            )

        if req.confirm_all_answered:
            for q in questions:
                if is_answer_present(q.get("answer")):
                    q["confirmed"] = True
                    q["updated_at"] = now_iso

    _persist_review_questions(session, questions)
    await db.commit()
    await db.refresh(session)
    return session


def build_application_questions_response(session: AutofillSession) -> ApplicationQuestionsResponse:
    """Build ApplicationQuestionsResponse from a persisted AutofillSession."""
    questions, summary, _ = _ensure_session_questions_loaded(session)
    return ApplicationQuestionsResponse(
        session_id=session.id,
        status=session.status,
        questions=[ApplicationQuestionSchema.model_validate(q) for q in questions],
        summary=ReviewSummarySchema.model_validate(summary),
    )


def build_suggested_answers_response(session: AutofillSession) -> SuggestedAnswersResponse:
    """Build SuggestedAnswersResponse containing verified suggestions for a session."""
    questions, _, _ = _ensure_session_questions_loaded(session)
    suggestions: list[SuggestedAnswerItemSchema] = []
    uncertain_count = 0
    for q in questions:
        if q.get("suggested_answer") is None and not q.get("is_uncertain"):
            continue
        if q.get("is_uncertain"):
            uncertain_count += 1
        suggestions.append(
            SuggestedAnswerItemSchema(
                field_key=str(q.get("field_key", "")),
                question_text=str(q.get("question_text", "")),
                question_type=str(q.get("question_type", "text")),
                question_category=str(q.get("question_category", "other_job_specific_questions")),
                required=bool(q.get("required", False)),
                suggested_answer=q.get("suggested_answer"),
                suggestion_source=str(q.get("suggestion_source", "none")),
                is_ai_generated=bool(q.get("is_ai_generated", False)),
                is_uncertain=bool(q.get("is_uncertain", False)),
                suggestion_reason=q.get("suggestion_reason"),
                options=q.get("options") or [],
            )
        )
    return SuggestedAnswersResponse(
        session_id=session.id,
        status=session.status,
        suggestions=suggestions,
        total_suggested=len(suggestions),
        uncertain_count=uncertain_count,
    )


def build_review_summary_response(session: AutofillSession) -> ReviewSummaryResponse:
    """Build ReviewSummaryResponse representing the saved non-submitted candidate draft."""
    questions, summary, reviewed_at = _ensure_session_questions_loaded(session)
    review_snap = extract_review_snapshot(session.diagnostic_metadata)
    return ReviewSummaryResponse(
        session_id=session.id,
        opportunity_id=session.opportunity_id,
        ats_provider=session.ats_provider,
        target_url=session.target_url,
        status=session.status,
        reviewed_at=reviewed_at,
        draft_saved=bool(review_snap.get("draft_saved", bool(review_snap))),
        submitted=False,
        notice=str(
            review_snap.get("notice")
            or (
                "Candidate answers and review status have been saved as a draft. "
                "External application was NOT submitted."
            )
        ),
        summary=ReviewSummarySchema.model_validate(summary),
        questions=[ApplicationQuestionSchema.model_validate(q) for q in questions],
    )


async def _get_session_with_owner_and_context(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> tuple[AutofillSession, uuid.UUID, Opportunity, Application | None]:
    """Load session with ownership verification alongside Opportunity & existing Application."""
    session = await get_autofill_session_by_id(db, session_id, user)
    prof_row = (
        await db.execute(
            select(CandidateProfile.user_id).where(
                CandidateProfile.id == session.candidate_profile_id
            )
        )
    ).scalar_one_or_none()
    if prof_row is None:
        raise CandidateProfileNotFoundError("Candidate profile for session could not be resolved.")

    opp = (
        await db.execute(select(Opportunity).where(Opportunity.id == session.opportunity_id))
    ).scalar_one_or_none()
    if opp is None:
        raise OpportunityUnavailableError(
            f"Opportunity '{session.opportunity_id}' is no longer available."
        )

    existing_app = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == session.candidate_profile_id,
                Application.opportunity_id == session.opportunity_id,
            )
        )
    ).scalar_one_or_none()

    return session, prof_row, opp, existing_app


async def evaluate_submission_readiness(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    *,
    resolve_dns: bool = False,
) -> tuple[AutofillSession, SubmissionReadinessResponse]:
    """Evaluate Phase 27.6 final submission readiness gates for an autofill session."""
    session, session_owner_uid, _, existing_app = await _get_session_with_owner_and_context(
        db, session_id, user
    )
    readiness = validate_submission_readiness(
        session,
        owner_user_id=user.id,
        session_owner_user_id=session_owner_uid,
        existing_application=existing_app,
        resolve_dns=resolve_dns,
    )
    resp = SubmissionReadinessResponse(
        session_id=session.id,
        status=session.status,
        ready=readiness.ready,
        checks=[ReadinessCheckItemSchema.model_validate(c.to_dict()) for c in readiness.checks],
        blocking_reasons=readiness.blocking_reasons,
        warnings=readiness.warnings,
        checked_at=readiness.checked_at,
    )
    return session, resp


async def build_final_review_response(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> FinalReviewResponse:
    """Build complete Phase 27.6 FinalReviewResponse for candidate confirmation screen."""
    session, session_owner_uid, opp, existing_app = await _get_session_with_owner_and_context(
        db, session_id, user
    )
    readiness = validate_submission_readiness(
        session,
        owner_user_id=user.id,
        session_owner_user_id=session_owner_uid,
        existing_application=existing_app,
        resolve_dns=False,
    )
    readiness_resp = SubmissionReadinessResponse(
        session_id=session.id,
        status=session.status,
        ready=readiness.ready,
        checks=[ReadinessCheckItemSchema.model_validate(c.to_dict()) for c in readiness.checks],
        blocking_reasons=readiness.blocking_reasons,
        warnings=readiness.warnings,
        checked_at=readiness.checked_at,
    )

    payload = session.normalized_payload or {}
    contact = payload.get("contact") if isinstance(payload.get("contact"), dict) else {}
    links = payload.get("links") if isinstance(payload.get("links"), dict) else {}
    candidate_summary = CandidateSubmissionSummarySchema(
        full_name=contact.get("full_name"),
        email=contact.get("email"),
        phone=contact.get("phone"),
        location=contact.get("location"),
        linkedin_url=links.get("linkedin_url"),
        github_url=links.get("github_url"),
        portfolio_url=links.get("portfolio_url"),
        education_count=len(payload.get("education") or []),
        experience_count=len(payload.get("experiences") or []),
        skills_count=len(payload.get("skills") or []),
    )

    exec_snap = extract_execution_snapshot(session.diagnostic_metadata)
    raw_att = exec_snap.get("resume_attachment")
    attachment = (
        ResumeAttachmentResultSchema.model_validate(raw_att)
        if isinstance(raw_att, dict)
        else ResumeAttachmentResultSchema()
    )

    insp = extract_inspection_snapshot(session.diagnostic_metadata)
    detected_fields = [f for f in (insp.get("detected_fields") or []) if isinstance(f, dict)]
    exec_by_key = {
        str(r.get("field_key")): r
        for r in (exec_snap.get("field_results") or [])
        if isinstance(r, dict) and r.get("field_key")
    }
    questions, _, _ = _ensure_session_questions_loaded(session)
    q_by_key = {str(q.get("field_key")): q for q in questions}

    required_fields: list[RequiredFieldStatusItemSchema] = []
    for f in detected_fields:
        if not f.get("required") or f.get("field_type") in ("submit", "button", "reset", "image"):
            continue
        fk = str(f.get("field_key") or "")
        ex = exec_by_key.get(fk)
        rq = q_by_key.get(fk)
        populated = bool(
            (ex and ex.get("status") in ("filled", "verified"))
            or (
                f.get("field_type") == "file"
                and attachment.status in ("attached_verified", "attached")
            )
            or (rq and is_answer_present(rq.get("answer")))
        )
        confirmed = bool(
            (rq and rq.get("confirmed"))
            or (ex and ex.get("status") in ("filled", "verified") and rq is None)
            or (
                f.get("field_type") == "file"
                and attachment.status in ("attached_verified", "attached")
            )
        )
        source = (
            str(rq.get("answer_source"))
            if rq and is_answer_present(rq.get("answer"))
            else (str(ex.get("mapping_source")) if ex and ex.get("mapping_source") else None)
        )
        required_fields.append(
            RequiredFieldStatusItemSchema(
                field_key=fk,
                label=str(f.get("label") or fk),
                field_type=str(f.get("field_type") or "text"),
                populated=populated,
                confirmed=confirmed,
                source=source,
            )
        )

    conf_valid, conf_reason, conf_data = is_confirmation_active(session, user.id)
    confirmation_state = SubmissionConfirmationStateSchema(
        confirmed=conf_valid,
        confirmation_id=conf_data.get("confirmation_id") if conf_data else None,
        confirmed_at=conf_data.get("confirmed_at") if conf_data else None,
        confirmed_by_user_id=conf_data.get("confirmed_by_user_id") if conf_data else None,
        session_id=str(session.id) if conf_data else None,
        expires_at=conf_data.get("expires_at") if conf_data else None,
        confirmation_note=conf_data.get("confirmation_note") if conf_data else None,
        invalidated_reason=None if conf_valid else (conf_reason if conf_data else None),
    )

    sub_snap = extract_submission_meta_snapshot(session.diagnostic_metadata)
    submission_result = build_submission_result_response(session) if sub_snap else None

    return FinalReviewResponse(
        session_id=session.id,
        opportunity_id=session.opportunity_id,
        company=opp.company,
        job_title=opp.title,
        ats_provider=session.ats_provider,
        application_url=session.target_url,
        status=session.status,
        external_submission_warning=(
            f"Continuing will submit your job application directly to external employer "
            f"{opp.company} ({session.ats_provider.title()}). "
            "Review all fields, attached resume, and screening answers carefully before confirming."
        ),
        candidate_summary=candidate_summary,
        resume_attachment=attachment,
        required_fields=required_fields,
        screening_answers=[ApplicationQuestionSchema.model_validate(q) for q in questions],
        readiness=readiness_resp,
        confirmation=confirmation_state,
        submission=submission_result,
    )


async def confirm_final_submission(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: ConfirmSubmissionRequest,
) -> ConfirmSubmissionResponse:
    """
    Record an explicit, server-authorized final confirmation bound to user & session.
    Blocks duplicate confirmations, expired/cancelled/submitted sessions, and unready forms.
    """
    if not settings.AUTOFILL_ENABLED:
        raise AutofillDisabledError(
            "External application autofill submission is currently disabled in system settings."
        )

    if not request.acknowledge_external_submission or not request.reviewed_summary_acknowledged:
        raise SubmissionConfirmationError(
            "Both external submission acknowledgement and final review confirmation are required."
        )

    session, session_owner_uid, _, existing_app = await _get_session_with_owner_and_context(
        db, session_id, user
    )

    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Application has already been submitted and verified.")
    if session.status == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value:
        raise AutofillStateError(
            "Session has an ambiguous previous submission outcome and cannot be re-confirmed."
        )
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled autofill session cannot be confirmed.")
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError("Autofill automation is currently running for this session.")

    # Prevent duplicate confirmations if an active valid confirmation already exists
    already_confirmed, _, _ = is_confirmation_active(session, user.id)
    if session.status == AutofillSessionStatus.AWAITING_CONFIRMATION.value and already_confirmed:
        raise AutofillStateError(
            "Final submission has already been explicitly confirmed for this session."
        )

    readiness = validate_submission_readiness(
        session,
        owner_user_id=user.id,
        session_owner_user_id=session_owner_uid,
        existing_application=existing_app,
        resolve_dns=False,
    )
    if not readiness.ready:
        raise SubmissionReadinessError(
            readiness.blocking_reasons[0],
            blocking_reasons=readiness.blocking_reasons,
        )

    now = datetime.now(UTC)
    sess_exp = session.expires_at
    if sess_exp.tzinfo is None:
        sess_exp = sess_exp.replace(tzinfo=UTC)
    conf_exp = min(sess_exp, now + timedelta(minutes=15))

    confirmation_id = str(uuid.uuid4())
    readiness_hash = compute_readiness_hash(session)

    diag = dict(session.diagnostic_metadata or {})
    sub = extract_submission_snapshot_dict(diag)
    sub["confirmation"] = {
        "confirmed": True,
        "confirmation_id": confirmation_id,
        "confirmed_at": now.isoformat(),
        "confirmed_by_user_id": str(user.id),
        "session_id": str(session.id),
        "readiness_hash": readiness_hash,
        "expires_at": conf_exp.isoformat(),
        "confirmation_note": request.confirmation_note,
    }
    sub["verification_status"] = SubmissionVerificationStatus.PENDING.value
    sub["errors"] = []
    diag["submission"] = sub

    session.diagnostic_metadata = diag
    session.status = AutofillSessionStatus.AWAITING_CONFIRMATION.value
    session.updated_at = now
    await db.commit()
    await db.refresh(session)

    logger.info(
        "[autofill.submission] Explicit confirmation %s recorded for session %s",
        confirmation_id,
        session.id,
    )
    return ConfirmSubmissionResponse(
        session_id=session.id,
        status=session.status,
        confirmed=True,
        confirmation_id=confirmation_id,
        confirmed_at=now.isoformat(),
        confirmed_by_user_id=str(user.id),
        expires_at=conf_exp.isoformat(),
    )


def extract_submission_snapshot_dict(diag: dict[str, Any]) -> dict[str, Any]:
    """Return a mutable copy of diag['submission']."""
    raw = diag.get("submission")
    return dict(raw) if isinstance(raw, dict) else {}


async def record_verified_application_tracking(
    db: AsyncSession,
    session: AutofillSession,
    *,
    submitted_at: datetime,
    confirmation_reference: str | None,
    confirmation_url: str | None,
) -> Application:
    """
    Create or upgrade internal Application tracking record strictly after external
    submission has been verified. Never creates duplicate rows per (candidate, opportunity).
    """
    existing = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == session.candidate_profile_id,
                Application.opportunity_id == session.opportunity_id,
            )
        )
    ).scalar_one_or_none()

    audit_parts = [
        f"Verified external application via {session.ats_provider}",
        f"session={session.id}",
    ]
    if confirmation_reference:
        audit_parts.append(f"ref={confirmation_reference}")
    if confirmation_url:
        audit_parts.append(f"url={confirmation_url[:200]}")
    audit_note = " | ".join(audit_parts)

    if existing is None:
        app_row = Application(
            candidate_profile_id=session.candidate_profile_id,
            opportunity_id=session.opportunity_id,
            status=ApplicationStatus.APPLIED,
            applied_date=submitted_at.date(),
            notes=audit_note,
        )
        db.add(app_row)
        await db.flush()
        db.add(
            ApplicationStatusHistory(
                application_id=app_row.id,
                status=ApplicationStatus.APPLIED,
                changed_at=datetime.now(UTC),
                notes=audit_note,
            )
        )
        await cache.invalidate_prefix(f"apps:list:{session.candidate_profile_id}")
        return app_row

    if existing.status == ApplicationStatus.SAVED:
        existing.status = ApplicationStatus.APPLIED
        existing.applied_date = existing.applied_date or submitted_at.date()
        existing.notes = f"{existing.notes}\n{audit_note}".strip() if existing.notes else audit_note
        db.add(
            ApplicationStatusHistory(
                application_id=existing.id,
                status=ApplicationStatus.APPLIED,
                changed_at=datetime.now(UTC),
                notes=audit_note,
            )
        )
    else:
        existing.notes = f"{existing.notes}\n{audit_note}".strip() if existing.notes else audit_note
        db.add(
            ApplicationStatusHistory(
                application_id=existing.id,
                status=existing.status,
                changed_at=datetime.now(UTC),
                notes=f"Confirmed external submission recorded: {audit_note}",
            )
        )

    await cache.invalidate_prefix(f"apps:list:{session.candidate_profile_id}")
    return existing


async def submit_confirmed_application(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: SubmitApplicationRequest | None = None,
    *,
    headless: bool | None = None,
    resolve_dns: bool = True,
    upload_dir: str | None = None,
) -> AutofillSession:
    """
    Execute user-confirmed external ATS application submission & verify outcome.
    Updates internal Application tracking strictly when verified evidence confirms submission.
    """
    if not settings.AUTOFILL_ENABLED:
        raise AutofillDisabledError(
            "External application submission is currently disabled in system settings."
        )

    session, session_owner_uid, _, existing_app = await _get_session_with_owner_and_context(
        db, session_id, user
    )

    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Application has already been submitted and verified.")
    if session.status == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value:
        raise AutofillStateError(
            "Previous submission outcome is uncertain/unknown; "
            "duplicate automated submission is blocked."
        )
    if session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        raise AutofillStateError(
            "Submission or browser automation is already running for this session."
        )
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled autofill session cannot be submitted.")

    req = request or SubmitApplicationRequest()
    conf_ok, conf_err, conf_data = is_confirmation_active(
        session,
        user.id,
        confirmation_id=req.confirmation_id,
    )
    if not conf_ok:
        raise SubmissionConfirmationError(
            conf_err or "Explicit submission confirmation is invalid."
        )

    # Re-validate destination URL and full readiness immediately prior to submission
    canonical_url, verified_ips = validate_external_application_url(
        session.target_url,
        resolve_dns=resolve_dns,
    )
    readiness = validate_submission_readiness(
        session,
        owner_user_id=user.id,
        session_owner_user_id=session_owner_uid,
        existing_application=existing_app,
        resolve_dns=resolve_dns,
    )
    if not readiness.ready:
        raise SubmissionReadinessError(
            readiness.blocking_reasons[0],
            blocking_reasons=readiness.blocking_reasons,
        )

    resume_obj: Resume | None = None
    if session.resume_id is not None:
        resume_obj = (
            await db.execute(
                select(Resume).where(
                    Resume.id == session.resume_id,
                    Resume.candidate_profile_id == session.candidate_profile_id,
                )
            )
        ).scalar_one_or_none()
        if resume_obj is None:
            raise ResumeNotFoundError("Selected resume is missing or unauthorized for submission.")

    # Acquire concurrency lock immediately prior to launching Playwright
    lock_now = datetime.now(UTC)
    diag = dict(session.diagnostic_metadata or {})
    sub = extract_submission_snapshot_dict(diag)
    sub["verification_status"] = SubmissionVerificationStatus.SUBMITTING.value
    sub["attempted_at"] = lock_now.isoformat()
    diag["verified_ips"] = verified_ips
    diag["submission"] = sub
    session.diagnostic_metadata = diag
    session.status = AutofillSessionStatus.ASSISTANT_LAUNCHED.value
    session.updated_at = lock_now
    await db.commit()
    await db.refresh(session)

    # Execute Playwright submission with verified confirmation
    outcome = await execute_controlled_ats_submission(
        session=session,
        resume=resume_obj,
        canonical_url=canonical_url,
        headless=headless,
        resolve_dns=resolve_dns,
        upload_dir=upload_dir,
    )

    await db.refresh(session)
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Session was cancelled while submission ran.")

    finish_now = datetime.now(UTC)
    diag = dict(session.diagnostic_metadata or {})
    sub = extract_submission_snapshot_dict(diag)
    sub["verification_status"] = outcome.verification_status
    sub["submitted_verified"] = outcome.submitted_verified
    sub["submitted_at"] = outcome.submitted_at
    sub["confirmation_reference"] = outcome.confirmation_reference
    sub["confirmation_url"] = outcome.confirmation_url
    sub["evidence"] = outcome.evidence
    sub["errors"] = outcome.errors
    sub["manual_intervention_reason"] = outcome.manual_intervention_reason
    sub["message"] = outcome.message
    sub["retry_allowed"] = outcome.retry_allowed
    if conf_data:
        sub["confirmation"] = conf_data

    # Invalidate reusable confirmation token if submission failed before completing
    if outcome.verification_status == SubmissionVerificationStatus.SUBMISSION_FAILED.value:
        sub["confirmation"] = None

    # Record internal Application tracking ONLY after verified external confirmation
    if outcome.submitted_verified:
        sub_dt = (
            datetime.fromisoformat(outcome.submitted_at) if outcome.submitted_at else finish_now
        )
        tracked_app = await record_verified_application_tracking(
            db,
            session,
            submitted_at=sub_dt,
            confirmation_reference=outcome.confirmation_reference,
            confirmation_url=outcome.confirmation_url,
        )
        sub["application_id"] = str(tracked_app.id)

    diag["submission"] = sub
    session.diagnostic_metadata = diag
    session.status = outcome.session_status
    session.updated_at = finish_now
    await db.commit()
    await db.refresh(session)

    logger.info(
        "[autofill.submission] Session %s (%s): verification=%s verified=%s ref=%s app=%s",
        session.id,
        session.ats_provider,
        outcome.verification_status,
        outcome.submitted_verified,
        outcome.confirmation_reference or "none",
        sub.get("application_id") or "none",
    )
    return session


def build_submission_result_response(session: AutofillSession) -> SubmissionResultResponse:
    """Build SubmissionResultResponse from persisted session telemetry."""
    sub = extract_submission_meta_snapshot(session.diagnostic_metadata)
    raw_app = sub.get("application_id")
    app_uuid = None
    if raw_app:
        try:
            app_uuid = uuid.UUID(str(raw_app))
        except ValueError:
            app_uuid = None

    return SubmissionResultResponse(
        session_id=session.id,
        opportunity_id=session.opportunity_id,
        ats_provider=session.ats_provider,
        target_url=session.target_url,
        status=session.status,
        verification_status=str(
            sub.get("verification_status") or SubmissionVerificationStatus.PENDING.value
        ),
        submitted_verified=bool(sub.get("submitted_verified", False)),
        submitted_at=sub.get("submitted_at"),
        confirmation_reference=sub.get("confirmation_reference"),
        confirmation_url=sub.get("confirmation_url"),
        application_id=app_uuid,
        evidence=list(sub.get("evidence") or []),
        errors=list(sub.get("errors") or []),
        manual_intervention_reason=sub.get("manual_intervention_reason"),
        retry_allowed=bool(sub.get("retry_allowed", False)),
        message=str(sub.get("message") or ""),
    )


def build_submission_verification_response(
    session: AutofillSession,
) -> SubmissionVerificationResponse:
    """Build SubmissionVerificationResponse from persisted session telemetry."""
    res = build_submission_result_response(session)
    return SubmissionVerificationResponse(
        session_id=res.session_id,
        opportunity_id=res.opportunity_id,
        status=res.status,
        verification_status=res.verification_status,
        submitted_verified=res.submitted_verified,
        submitted_at=res.submitted_at,
        confirmation_reference=res.confirmation_reference,
        confirmation_url=res.confirmation_url,
        application_id=res.application_id,
        evidence=res.evidence,
        errors=res.errors,
        manual_intervention_reason=res.manual_intervention_reason,
        retry_allowed=res.retry_allowed,
    )


def get_autofill_capabilities() -> AutofillCapabilitiesResponse:
    """Report actual runtime availability of browser automation without launching Chromium."""
    playwright_installed = find_spec("playwright") is not None
    autofill_enabled = bool(settings.AUTOFILL_ENABLED)
    browser_available = autofill_enabled and playwright_installed

    if not autofill_enabled:
        reason = (
            "Automated headless browser inspection and form submission are disabled in this "
            "deployment (512 MB memory limit). You can prepare your application packet, review "
            "missing fields, save draft answers, and continue manually on the employer's site."
        )
    elif not playwright_installed:
        reason = (
            "Playwright browser automation is not installed in this environment. Guided manual "
            "application preparation remains available."
        )
    else:
        reason = (
            "Headless ATS inspection and assisted autofill are available for supported "
            "Greenhouse and Lever links (explicit user confirmation still required)."
        )

    return AutofillCapabilitiesResponse(
        autofill_enabled=autofill_enabled,
        browser_automation_available=browser_available,
        manual_preparation_available=True,
        supported_ats_providers=[ATSProvider.GREENHOUSE.value, ATSProvider.LEVER.value],
        allowed_ats_domains=list(settings.AUTOFILL_ALLOWED_ATS_DOMAINS),
        reason=reason,
    )


async def list_autofill_sessions_for_user(
    db: AsyncSession,
    user: User,
    *,
    opportunity_id: uuid.UUID | None = None,
    include_terminal: bool = False,
) -> AutofillSessionListResponse:
    """List preparation/autofill sessions owned strictly by the authenticated user."""
    now = datetime.now(UTC)
    stmt = (
        select(AutofillSession)
        .join(CandidateProfile, AutofillSession.candidate_profile_id == CandidateProfile.id)
        .where(CandidateProfile.user_id == user.id)
    )
    if opportunity_id is not None:
        stmt = stmt.where(AutofillSession.opportunity_id == opportunity_id)
    if not include_terminal:
        stmt = stmt.where(
            AutofillSession.status.notin_(
                [
                    AutofillSessionStatus.CANCELLED.value,
                    AutofillSessionStatus.SUBMITTED_VERIFIED.value,
                ]
            ),
            AutofillSession.expires_at > now,
        )
    stmt = stmt.order_by(AutofillSession.updated_at.desc()).limit(25)
    rows = list((await db.execute(stmt)).scalars().all())
    return AutofillSessionListResponse(
        items=[AutofillSessionResponse.model_validate(s) for s in rows],
        total=len(rows),
    )


def _compute_mandatory_preparation_gaps(
    norm_payload: dict[str, Any],
    saved_answers: dict[str, str],
) -> list[PreparationMissingFieldSchema]:
    """Identify missing mandatory candidate fields without fabricating values."""
    contact = norm_payload.get("contact") if isinstance(norm_payload.get("contact"), dict) else {}
    resume_meta = norm_payload.get("resume")
    gaps: list[PreparationMissingFieldSchema] = []

    checks = [
        (
            "contact.full_name",
            "Full Name",
            "contact",
            bool(str(contact.get("full_name") or "").strip()),
            "Add your full name in Candidate Profile or provide it below.",
        ),
        (
            "contact.email",
            "Email Address",
            "contact",
            bool(str(contact.get("email") or "").strip()),
            "Confirm the email address to include on your application.",
        ),
        (
            "contact.phone",
            "Phone Number",
            "contact",
            bool(str(contact.get("phone") or "").strip()),
            "Add your phone number in Profile or provide it in missing info below.",
        ),
        (
            "resume",
            "Resume Document",
            "resume",
            resume_meta is not None,
            "Upload and activate a PDF/DOCX/TXT resume on the Resume page before applying.",
        ),
    ]
    for key, label, category, present, hint in checks:
        if not present and not str(saved_answers.get(key) or "").strip():
            gaps.append(
                PreparationMissingFieldSchema(
                    field_key=key,
                    label=label,
                    category=category,
                    required=True,
                    hint=hint,
                )
            )
    return gaps


def _build_preparation_packet_response(
    session: AutofillSession,
    opp: Opportunity,
    resume: Resume | None,
    existing_app: Application | None,
) -> ApplicationPreparationPacketResponse:
    caps = get_autofill_capabilities()
    diag = session.diagnostic_metadata or {}
    prep = diag.get("preparation") if isinstance(diag.get("preparation"), dict) else {}
    saved_answers = (
        {str(k): str(v) for k, v in prep.get("saved_answers", {}).items() if v is not None}
        if isinstance(prep.get("saved_answers"), dict)
        else {}
    )
    prep_notes = prep.get("notes") if isinstance(prep.get("notes"), str) else None
    ats_supported = session.ats_provider in (
        ATSProvider.GREENHOUSE.value,
        ATSProvider.LEVER.value,
    )
    manual_required = (not caps.browser_automation_available) or (not ats_supported)
    if not caps.browser_automation_available:
        guidance = (
            "Browser automation is disabled in this deployment (512 MB limit). Your profile, "
            "resume, and saved answers are prepared below as a draft—open the official site to "
            "submit manually, then mark Applied."
        )
    elif not ats_supported:
        guidance = (
            f"External host ({session.ats_provider}) uses manual submission. Use the prepared "
            "fields and answers below when completing the employer's official application form."
        )
    else:
        guidance = (
            "Application packet is ready. You may inspect and autofill supported ATS form fields, "
            "then review and explicitly confirm before submitting."
        )

    gaps = _compute_mandatory_preparation_gaps(session.normalized_payload or {}, saved_answers)
    return ApplicationPreparationPacketResponse(
        session_id=session.id,
        opportunity_id=opp.id,
        opportunity_title=opp.title,
        opportunity_company=opp.company,
        status=session.status,
        ats_provider=session.ats_provider,
        ats_supported=ats_supported,
        browser_automation_available=caps.browser_automation_available,
        manual_continue_required=manual_required,
        guidance_message=guidance,
        target_url=session.target_url,
        normalized_payload=session.normalized_payload or {},
        missing_fields=list(session.missing_fields or []),
        missing_mandatory_fields=gaps,
        saved_answers=saved_answers,
        preparation_notes=prep_notes,
        resume_id=resume.id if resume else session.resume_id,
        resume_filename=resume.filename if resume else None,
        linked_application_id=existing_app.id if existing_app else None,
        linked_application_status=existing_app.status.value if existing_app else None,
        expires_at=session.expires_at,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


async def prepare_application_packet(
    db: AsyncSession,
    user: User,
    request: ApplicationPreparePacketRequest,
    *,
    resolve_dns: bool = False,
) -> ApplicationPreparationPacketResponse:
    """
    Browser-free application preparation workflow usable on 512 MB production hosts
    and across all public job boards. Never launches Chromium and never marks APPLIED.
    """
    profile_stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user.id)
        .options(
            selectinload(CandidateProfile.user),
            selectinload(CandidateProfile.skills),
            selectinload(CandidateProfile.educations),
            selectinload(CandidateProfile.experiences),
            selectinload(CandidateProfile.projects),
        )
    )
    profile = (await db.execute(profile_stmt)).scalar_one_or_none()
    if profile is None:
        raise CandidateProfileNotFoundError(
            "Candidate profile not found. Please initialize your candidate profile "
            "before preparing an application."
        )

    opp = (
        await db.execute(select(Opportunity).where(Opportunity.id == request.opportunity_id))
    ).scalar_one_or_none()
    if opp is None:
        raise OpportunityUnavailableError(f"Opportunity '{request.opportunity_id}' not found.")
    if not opp.is_active:
        raise OpportunityUnavailableError(
            f"Opportunity '{opp.title}' is inactive and cannot be applied to."
        )

    canonical_url = ""
    verified_ips: list[str] = []
    if opp.job_url and opp.job_url.strip():
        canonical_url, verified_ips = validate_external_application_url(
            opp.job_url,
            resolve_dns=resolve_dns,
            require_allowlisted_domain=False,
            allow_http=True,
        )

    detection = detect_ats_provider(canonical_url) if canonical_url else None
    provider_val = detection.provider.value if detection else ATSProvider.UNSUPPORTED.value

    resume: Resume | None = None
    if request.resume_id is not None:
        resume = (
            await db.execute(
                select(Resume).where(
                    Resume.id == request.resume_id,
                    Resume.candidate_profile_id == profile.id,
                )
            )
        ).scalar_one_or_none()
        if resume is None:
            raise ResumeNotFoundError(
                f"Resume '{request.resume_id}' not found or does not belong to your profile."
            )
    else:
        resume = (
            await db.execute(
                select(Resume)
                .where(Resume.candidate_profile_id == profile.id, Resume.is_active.is_(True))
                .order_by(Resume.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    norm_payload, missing_fields = build_normalized_autofill_payload(profile, resume)
    cleaned_custom = {
        str(k).strip(): str(v).strip()
        for k, v in (request.custom_answers or {}).items()
        if str(k).strip() and str(v).strip()
    }

    now = datetime.now(UTC)
    timeout_minutes = max(5, settings.AUTOFILL_SESSION_TIMEOUT_MINUTES)
    expires_at = now + timedelta(minutes=timeout_minutes)

    existing_session = (
        await db.execute(
            select(AutofillSession)
            .where(
                AutofillSession.candidate_profile_id == profile.id,
                AutofillSession.opportunity_id == opp.id,
                AutofillSession.status.notin_(
                    [
                        AutofillSessionStatus.CANCELLED.value,
                        AutofillSessionStatus.SUBMITTED_VERIFIED.value,
                        AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
                    ]
                ),
                AutofillSession.expires_at > now,
            )
            .order_by(AutofillSession.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    if existing_session is not None:
        diag = dict(existing_session.diagnostic_metadata or {})
        prep = dict(diag.get("preparation") or {})
        saved_answers = dict(prep.get("saved_answers") or {})
        saved_answers.update(cleaned_custom)
        prep["saved_answers"] = saved_answers
        prep["updated_at"] = now.isoformat()
        diag["preparation"] = prep
        if verified_ips:
            diag["verified_ips"] = verified_ips
        existing_session.normalized_payload = norm_payload
        existing_session.missing_fields = missing_fields
        existing_session.resume_id = resume.id if resume else None
        existing_session.target_url = canonical_url
        existing_session.ats_provider = provider_val
        existing_session.diagnostic_metadata = diag
        existing_session.expires_at = expires_at
        existing_session.updated_at = now
        session = existing_session
    else:
        diag = {
            "verified_ips": verified_ips,
            "preparation": {
                "saved_answers": cleaned_custom,
                "notes": None,
                "updated_at": now.isoformat(),
            },
        }
        session = AutofillSession(
            candidate_profile_id=profile.id,
            opportunity_id=opp.id,
            resume_id=resume.id if resume else None,
            ats_provider=provider_val,
            target_url=canonical_url,
            status=AutofillSessionStatus.DATA_MAPPED.value,
            normalized_payload=norm_payload,
            missing_fields=missing_fields,
            diagnostic_metadata=diag,
            expires_at=expires_at,
        )
        db.add(session)

    # Optionally save/reuse a SAVED application draft (strictly never APPLIED)
    existing_app = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == profile.id,
                Application.opportunity_id == opp.id,
            )
        )
    ).scalar_one_or_none()

    if existing_app is None and request.save_application_draft:
        note = "Prepared application packet draft (not yet submitted)."
        existing_app = Application(
            candidate_profile_id=profile.id,
            opportunity_id=opp.id,
            status=ApplicationStatus.SAVED,
            applied_date=None,
            notes=note,
        )
        db.add(existing_app)
        await db.flush()
        db.add(
            ApplicationStatusHistory(
                application_id=existing_app.id,
                status=ApplicationStatus.SAVED,
                notes=note,
            )
        )
        await cache.invalidate_prefix(f"apps:list:{profile.id}")

    await db.commit()
    await db.refresh(session)
    if existing_app is not None:
        await db.refresh(existing_app)

    return _build_preparation_packet_response(session, opp, resume, existing_app)


async def save_preparation_answers(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: SavePreparationAnswersRequest,
) -> ApplicationPreparationPacketResponse:
    """Save candidate-supplied preparation answers and notes onto an unfinished session."""
    session = await get_autofill_session_by_id(db, session_id, user)
    if session.status in (
        AutofillSessionStatus.CANCELLED.value,
        AutofillSessionStatus.SUBMITTED_VERIFIED.value,
        AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
    ):
        raise AutofillStateError(f"Session in status '{session.status}' cannot be edited.")

    for key, val in request.answers.items():
        if not str(key).strip():
            raise AnswerValidationError("Answer field key cannot be empty.")
        if len(str(val)) > 2000:
            raise AnswerValidationError(
                f"Answer for '{key}' exceeds maximum length of 2000 characters."
            )

    now = datetime.now(UTC)
    diag = dict(session.diagnostic_metadata or {})
    prep = dict(diag.get("preparation") or {})
    saved = dict(prep.get("saved_answers") or {})
    for key, val in request.answers.items():
        cleaned_key = str(key).strip()
        cleaned_val = str(val).strip()
        if cleaned_val:
            saved[cleaned_key] = cleaned_val
        else:
            saved.pop(cleaned_key, None)
    prep["saved_answers"] = saved
    if request.notes is not None:
        prep["notes"] = request.notes.strip() or None
    prep["updated_at"] = now.isoformat()
    diag["preparation"] = prep
    invalidate_submission_confirmation_on_diag(diag)

    session.diagnostic_metadata = diag
    if session.status == AutofillSessionStatus.DATA_MAPPED.value:
        session.status = AutofillSessionStatus.CANDIDATE_REVIEW.value
    session.updated_at = now
    await db.commit()
    await db.refresh(session)

    opp = (
        await db.execute(select(Opportunity).where(Opportunity.id == session.opportunity_id))
    ).scalar_one()
    resume = None
    if session.resume_id is not None:
        resume = (
            await db.execute(select(Resume).where(Resume.id == session.resume_id))
        ).scalar_one_or_none()
    existing_app = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == session.candidate_profile_id,
                Application.opportunity_id == session.opportunity_id,
            )
        )
    ).scalar_one_or_none()
    return _build_preparation_packet_response(session, opp, resume, existing_app)
