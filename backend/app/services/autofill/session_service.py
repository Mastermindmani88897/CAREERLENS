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
    ActiveSessionBriefSchema,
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
    SingleApplicationAnswersRequest,
    SingleApplicationApplyRequest,
    SingleApplicationStateResponse,
    SubmissionConfirmationStateSchema,
    SubmissionReadinessResponse,
    SubmissionResultResponse,
    SubmissionVerificationResponse,
    SubmitApplicationRequest,
    SuggestedAnswerItemSchema,
    SuggestedAnswersResponse,
    UpdateSingleAnswerRequest,
    VerifyPortalSubmissionRequest,
    extract_execution_snapshot,
    extract_inspection_snapshot,
    extract_review_snapshot,
    extract_submission_meta_snapshot,
)
from app.services.autofill.browser_manager import open_secure_browser_session
from app.services.autofill.exceptions import (
    AccessRestrictedError,
    ActiveApplicationConflictError,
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
from app.services.autofill.worker_client import (
    is_browser_worker_configured,
    read_authorized_resume_base64,
    worker_close_session,
    worker_fill_portal,
    worker_inspect_portal,
    worker_verify_portal_submission,
)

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

    await _ensure_no_other_active_session(db, profile.id, opp.id, now=now)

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
    await worker_close_session(str(session.id))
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
    worker_configured = is_browser_worker_configured()
    browser_available = worker_configured or (autofill_enabled and playwright_installed)

    if worker_configured:
        reason = (
            "Standalone Playwright browser automation worker is connected for single-opportunity "
            "inspection, filling, and post-submission verification. "
            "Final Submit stays user-controlled."
        )
    elif not autofill_enabled:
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
            "Greenhouse, Lever, and direct career links (explicit user submission required)."
        )

    return AutofillCapabilitiesResponse(
        autofill_enabled=autofill_enabled or worker_configured,
        worker_configured=worker_configured,
        browser_automation_available=browser_available,
        manual_preparation_available=True,
        single_application_only=True,
        supported_ats_providers=[
            ATSProvider.GREENHOUSE.value,
            ATSProvider.LEVER.value,
            "direct_career",
        ],
        allowed_ats_domains=list(settings.AUTOFILL_ALLOWED_ATS_DOMAINS),
        active_session=None,
        reason=reason,
    )


async def get_runtime_capabilities_for_user(
    db: AsyncSession,
    user: User,
) -> AutofillCapabilitiesResponse:
    """Return runtime browser capabilities along with any single active application lock."""
    caps = get_autofill_capabilities()
    now = datetime.now(UTC)
    stmt = (
        select(AutofillSession, Opportunity.title)
        .join(CandidateProfile, AutofillSession.candidate_profile_id == CandidateProfile.id)
        .join(Opportunity, AutofillSession.opportunity_id == Opportunity.id)
        .where(
            CandidateProfile.user_id == user.id,
            AutofillSession.status.in_(
                [
                    AutofillSessionStatus.PREPARATION_PENDING.value,
                    AutofillSessionStatus.DATA_MAPPED.value,
                    AutofillSessionStatus.CANDIDATE_REVIEW.value,
                    AutofillSessionStatus.ASSISTANT_LAUNCHED.value,
                    AutofillSessionStatus.FIELDS_POPULATED.value,
                    AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value,
                    AutofillSessionStatus.AWAITING_CONFIRMATION.value,
                ]
            ),
            AutofillSession.expires_at > now,
        )
        .order_by(AutofillSession.updated_at.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).first()
    if row is not None:
        sess, opp_title = row
        caps.active_session = ActiveSessionBriefSchema(
            session_id=sess.id,
            opportunity_id=sess.opportunity_id,
            opportunity_title=opp_title,
            status=sess.status,
        )
    return caps


async def _ensure_no_other_active_session(
    db: AsyncSession,
    profile_id: uuid.UUID,
    opportunity_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> None:
    """Enforce strictly ONE active external application session per candidate."""
    check_now = now or datetime.now(UTC)
    stmt = (
        select(AutofillSession, Opportunity.title)
        .join(Opportunity, AutofillSession.opportunity_id == Opportunity.id)
        .where(
            AutofillSession.candidate_profile_id == profile_id,
            AutofillSession.opportunity_id != opportunity_id,
            AutofillSession.status.in_(
                [
                    AutofillSessionStatus.PREPARATION_PENDING.value,
                    AutofillSessionStatus.DATA_MAPPED.value,
                    AutofillSessionStatus.CANDIDATE_REVIEW.value,
                    AutofillSessionStatus.ASSISTANT_LAUNCHED.value,
                    AutofillSessionStatus.FIELDS_POPULATED.value,
                    AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value,
                    AutofillSessionStatus.AWAITING_CONFIRMATION.value,
                ]
            ),
            AutofillSession.expires_at > check_now,
        )
        .order_by(AutofillSession.updated_at.desc())
        .limit(1)
    )
    row = (await db.execute(stmt)).first()
    if row is not None:
        active_sess, opp_title = row
        raise ActiveApplicationConflictError(
            f"An application for '{opp_title}' is already active. "
            "Complete or cancel it before starting another opportunity application.",
            active_session_id=str(active_sess.id),
            active_opportunity_id=str(active_sess.opportunity_id),
            active_opportunity_title=opp_title,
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

    await _ensure_no_other_active_session(db, profile.id, opp.id, now=now)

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
                changed_at=now,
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
    sub = extract_submission_snapshot_dict(diag)
    if sub.get("verification_status") in (
        SubmissionVerificationStatus.VERIFICATION_PENDING.value,
        SubmissionVerificationStatus.SUBMISSION_FAILED.value,
    ):
        sub["verification_status"] = SubmissionVerificationStatus.PENDING.value
        diag["submission"] = sub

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


def _compute_single_workflow_stage(
    session: AutofillSession,
    *,
    gaps_count: int,
    unanswered_questions: int,
) -> str:
    """Map internal session state onto explicit Phase 36 single-opportunity stages."""
    diag = session.diagnostic_metadata or {}
    sub = extract_submission_meta_snapshot(diag)
    vstatus = str(sub.get("verification_status") or "").lower()

    if session.status == AutofillSessionStatus.CANCELLED.value:
        return "cancelled"
    if (
        session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value
        or vstatus == "submitted_verified"
    ):
        return "submitted_verified"
    if (
        session.status == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value
        or vstatus == "submission_unknown"
    ):
        return "submission_unknown"
    if vstatus == "submission_failed":
        return "submission_failed"
    if (
        session.status == AutofillSessionStatus.AWAITING_CONFIRMATION.value
        or vstatus == "verification_pending"
    ):
        return "awaiting_submission"
    if (
        gaps_count > 0
        or unanswered_questions > 0
        or session.status == AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
    ):
        return "awaiting_user_information"
    if session.status in (
        AutofillSessionStatus.FIELDS_POPULATED.value,
        AutofillSessionStatus.CANDIDATE_REVIEW.value,
    ):
        return "ready_for_review"
    return "prepared"


def _build_worker_fill_items(
    detected_fields: list[dict[str, Any]],
    mappings: list[dict[str, Any]],
    saved_answers: dict[str, str],
) -> list[dict[str, Any]]:
    """Combine verified profile mappings with explicit user-supplied answers (never inventing)."""
    map_by_key = {str(m.get("field_key")): m for m in mappings if m.get("field_key")}
    items: list[dict[str, Any]] = []
    for fld in detected_fields:
        fk = str(fld.get("field_key") or "")
        ftype = str(fld.get("field_type") or "text")
        if ftype == "file":
            continue
        label = str(fld.get("label") or fk)
        m = map_by_key.get(fk) or {}
        val = None
        src = m.get("candidate_source")

        if fk in saved_answers and str(saved_answers[fk]).strip():
            val = str(saved_answers[fk]).strip()
            src = "candidate_provided"
        elif (
            "cover" in label.lower()
            and "cover_letter" in saved_answers
            and str(saved_answers["cover_letter"]).strip()
        ):
            val = str(saved_answers["cover_letter"]).strip()
            src = "candidate_provided"
        elif m.get("mapping_status") == "mapped" and not m.get("requires_review"):
            val = m.get("mapped_value")

        raw_strats = list(fld.get("locator_strategies") or [])
        if not raw_strats and isinstance(fld.get("locator_strategy"), dict):
            ls = fld["locator_strategy"]
            if ls.get("strategy") and ls.get("value"):
                raw_strats.append({"strategy": ls["strategy"], "value": ls["value"]})
            for fb in ls.get("fallback_selectors") or []:
                if fb:
                    raw_strats.append({"strategy": "css", "value": fb})

        items.append(
            {
                "field_key": fk,
                "label": label,
                "field_type": ftype,
                "required": bool(fld.get("required", False)),
                "value": val,
                "candidate_source": src,
                "locator_strategies": raw_strats,
                "overwrite_existing": bool(src == "candidate_provided"),
            }
        )
    return items


def _build_single_application_state(
    session: AutofillSession,
    opp: Opportunity,
    resume: Resume | None,
    existing_app: Application | None,
) -> SingleApplicationStateResponse:
    """Build clean single-opportunity workflow view from persisted session state."""
    caps = get_autofill_capabilities()
    diag = session.diagnostic_metadata or {}
    insp = extract_inspection_snapshot(diag)
    exec_snap = extract_execution_snapshot(diag)
    rev_snap = extract_review_snapshot(diag)
    sub_snap = extract_submission_meta_snapshot(diag)
    prep = diag.get("preparation") if isinstance(diag.get("preparation"), dict) else {}
    saved_answers = {
        str(k): str(v) for k, v in (prep.get("saved_answers") or {}).items() if str(v).strip()
    }
    gaps = _compute_mandatory_preparation_gaps(session.normalized_payload or {}, saved_answers)
    questions = [
        ApplicationQuestionSchema.model_validate(q) for q in (rev_snap.get("questions") or [])
    ]
    unanswered_q = sum(1 for q in questions if q.required and not is_answer_present(q.answer))
    gaps_for_stage = 0 if insp.get("form_detected") else len(gaps)
    stage = _compute_single_workflow_stage(
        session,
        gaps_count=gaps_for_stage,
        unanswered_questions=unanswered_q,
    )

    browser_used = bool(insp.get("form_detected") or exec_snap)
    manual_required = (not caps.browser_automation_available) or (
        session.ats_provider == ATSProvider.UNSUPPORTED.value and not insp.get("form_detected")
    )

    if stage == "submitted_verified":
        guidance = "Employer submission confirmed and application tracking updated."
    elif stage == "submission_unknown":
        guidance = (
            "Submission outcome is uncertain or browser connection closed unexpectedly. "
            "Check your email or employer portal before retrying."
        )
    elif stage == "submission_failed":
        guidance = (
            "Employer portal reported missing or invalid fields preventing submission. "
            "Correct the highlighted details below and re-try."
        )
    elif stage == "awaiting_user_information":
        guidance = (
            "Please supply missing required details or unanswered screening questions below. "
            "CareerLens will never fabricate answers."
        )
    elif browser_used:
        guidance = (
            "Supported fields and your resume have been populated on the employer portal without "
            "submitting. Review the form, press the employer's Submit button directly on the "
            "portal, then click Verify Employer Confirmation."
        )
    else:
        guidance = caps.reason

    detected_schemas = [
        DetectedFormFieldSchema.model_validate(f) for f in (insp.get("detected_fields") or [])
    ]
    mapping_schemas = [
        FieldMappingItemSchema.model_validate(m) for m in (insp.get("field_mappings") or [])
    ]
    exec_summary = (
        ExecutionSummarySchema(
            total_detected_fields=int(exec_snap.get("total_detected_fields", 0)),
            filled_count=int(exec_snap.get("filled_count", 0)),
            verified_count=int(exec_snap.get("verified_count", 0)),
            skipped_count=int(exec_snap.get("skipped_count", 0)),
            failed_count=int(exec_snap.get("failed_count", 0)),
        )
        if exec_snap
        else None
    )
    res_att = (
        ResumeAttachmentResultSchema.model_validate(exec_snap["resume_attachment"])
        if isinstance(exec_snap.get("resume_attachment"), dict)
        else None
    )

    return SingleApplicationStateResponse(
        session_id=session.id,
        opportunity_id=opp.id,
        opportunity_title=opp.title,
        opportunity_company=opp.company,
        target_url=session.target_url,
        portal_provider=session.ats_provider,
        session_status=session.status,
        workflow_stage=stage,
        browser_automation_available=caps.browser_automation_available,
        browser_automation_used=browser_used,
        manual_continue_required=manual_required,
        form_detected=bool(insp.get("form_detected")),
        detected_fields=detected_schemas,
        field_mappings=mapping_schemas,
        missing_mandatory_fields=[] if insp.get("form_detected") else gaps,
        questions=questions,
        saved_answers=saved_answers,
        execution_summary=exec_summary,
        resume_attachment=res_att,
        resume_filename=resume.filename if resume else None,
        linked_application_id=existing_app.id if existing_app else None,
        linked_application_status=existing_app.status.value if existing_app else None,
        verification_status=sub_snap.get("verification_status"),
        confirmation_reference=sub_snap.get("confirmation_reference"),
        verification_evidence=list(sub_snap.get("evidence") or []),
        guidance_message=guidance,
        expires_at=session.expires_at,
        updated_at=session.updated_at,
    )


async def start_single_opportunity_application(
    db: AsyncSession,
    user: User,
    request: SingleApplicationApplyRequest,
    *,
    resolve_dns: bool = True,
) -> SingleApplicationStateResponse:
    """
    Phase 36 single-opportunity Apply workflow:
    - Enforces strictly ONE active external application per candidate.
    - Creates or resumes independent session + single SAVED Application draft.
    - Uses standalone Playwright worker (or local Playwright if enabled) when available
      to open the portal, inspect fields, fill verified profile fields, and attach resume
      without clicking Submit. Falls back cleanly to guided manual packet on 512 MB hosts.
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
            "Candidate profile not found. Please initialize your profile before applying."
        )

    opp = (
        await db.execute(select(Opportunity).where(Opportunity.id == request.opportunity_id))
    ).scalar_one_or_none()
    if opp is None:
        raise OpportunityUnavailableError(f"Opportunity '{request.opportunity_id}' not found.")
    if not opp.is_active:
        raise OpportunityUnavailableError(f"Opportunity '{opp.title}' is inactive.")
    if not opp.job_url or not opp.job_url.strip():
        raise OpportunityUnavailableError(
            f"Opportunity '{opp.title}' does not specify an external application URL."
        )

    allow_direct = bool(request.allow_direct_career and settings.AUTOFILL_ALLOW_DIRECT_CAREER_PAGES)
    canonical_url, verified_ips = validate_external_application_url(
        opp.job_url,
        resolve_dns=resolve_dns,
        require_allowlisted_domain=not allow_direct,
        allow_http=False,
    )
    detection = detect_ats_provider(canonical_url)
    provider_val = detection.provider.value if detection.is_supported else "direct_career"

    now = datetime.now(UTC)
    await _ensure_no_other_active_session(db, profile.id, opp.id, now=now)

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
    expires_at = now + timedelta(minutes=max(5, settings.AUTOFILL_SESSION_TIMEOUT_MINUTES))

    session = (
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

    if session is None:
        session = AutofillSession(
            candidate_profile_id=profile.id,
            opportunity_id=opp.id,
            resume_id=resume.id if resume else None,
            ats_provider=provider_val,
            target_url=canonical_url,
            status=AutofillSessionStatus.DATA_MAPPED.value,
            normalized_payload=norm_payload,
            missing_fields=missing_fields,
            diagnostic_metadata={
                "verified_ips": verified_ips,
                "preparation": {"saved_answers": {}, "notes": None, "updated_at": now.isoformat()},
            },
            expires_at=expires_at,
        )
        db.add(session)
        await db.flush()
    else:
        session.resume_id = resume.id if resume else None
        session.ats_provider = provider_val
        session.target_url = canonical_url
        session.normalized_payload = norm_payload
        session.missing_fields = missing_fields
        session.expires_at = expires_at
        session.updated_at = now

    existing_app = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == profile.id,
                Application.opportunity_id == opp.id,
            )
        )
    ).scalar_one_or_none()
    if existing_app is None:
        draft_note = f"Prepared application workflow for {opp.title} (not yet submitted)."
        existing_app = Application(
            candidate_profile_id=profile.id,
            opportunity_id=opp.id,
            status=ApplicationStatus.SAVED,
            applied_date=None,
            notes=draft_note,
        )
        db.add(existing_app)
        await db.flush()
        db.add(
            ApplicationStatusHistory(
                application_id=existing_app.id,
                status=ApplicationStatus.SAVED,
                changed_at=now,
                notes=draft_note,
            )
        )
        await cache.invalidate_prefix(f"apps:list:{profile.id}")

    # Run isolated browser worker OR local Playwright when available (NEVER auto-submitting)
    if is_browser_worker_configured():
        await db.commit()
        await db.refresh(session)
        await _run_worker_inspect_and_fill(
            session=session,
            resume=resume,
            open_interactive=request.open_interactive,
        )
        session.updated_at = datetime.now(UTC)
    elif settings.AUTOFILL_ENABLED and find_spec("playwright") is not None:
        await db.commit()
        await db.refresh(session)
        await _run_local_playwright_inspect_and_fill(
            session=session,
            resume=resume,
            resolve_dns=resolve_dns,
        )
        session.updated_at = datetime.now(UTC)

    await db.commit()
    await db.refresh(session)
    await db.refresh(existing_app)
    return _build_single_application_state(session, opp, resume, existing_app)


async def _run_worker_inspect_and_fill(
    *,
    session: AutofillSession,
    resume: Resume | None,
    open_interactive: bool,
) -> None:
    """Delegate form inspection & verified field filling to isolated Playwright worker."""
    diag = dict(session.diagnostic_metadata or {})
    prep = dict(diag.get("preparation") or {})
    saved_answers = dict(prep.get("saved_answers") or {})

    insp_res = await worker_inspect_portal(
        session_id=str(session.id),
        target_url=session.target_url,
        portal_provider=session.ats_provider,
        open_interactive=open_interactive,
    )
    if insp_res.get("blocked_by_barrier"):
        reason = str(insp_res.get("barrier_reason") or "Portal requires manual action.")
        diag["inspection"] = {
            "inspected_at": datetime.now(UTC).isoformat(),
            "status": "restricted",
            "form_detected": False,
            "error_summary": reason,
        }
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        return

    raw_fields = list(insp_res.get("detected_fields") or [])
    detected_objs: list[DetectedFormField] = []
    for f in raw_fields:
        strats = f.get("locator_strategies") or []
        primary_strat = None
        if strats:
            first = strats[0]
            primary_strat = FieldLocatorStrategy(
                strategy=str(first.get("strategy") or "css"),
                value=str(first.get("value") or ""),
                fallback_selectors=[
                    str(s.get("value") or "") for s in strats[1:] if s.get("value")
                ],
            )
        detected_objs.append(
            DetectedFormField(
                field_key=str(f.get("field_key")),
                field_type=str(f.get("field_type") or "text"),
                label=str(f.get("label") or f.get("field_key")),
                accessible_name=str(f.get("accessible_name") or ""),
                required=bool(f.get("required", False)),
                name_attr=f.get("name_attr"),
                id_attr=f.get("id_attr"),
                autocomplete=f.get("autocomplete"),
                placeholder=f.get("placeholder"),
                description=f.get("description"),
                options=[
                    FieldOption(value=str(o.get("value", "")), label=str(o.get("label", "")))
                    for o in (f.get("options") or [])
                ],
                accept=f.get("accept"),
                locator_strategy=primary_strat,
            )
        )
    map_res = map_form_fields_to_candidate(detected_objs, session.normalized_payload or {})
    mappings_dicts = [m.to_dict() for m in map_res.mappings]

    diag["inspection"] = {
        "inspected_at": datetime.now(UTC).isoformat(),
        "status": "completed",
        "form_detected": bool(insp_res.get("form_detected")),
        "page_url": insp_res.get("final_url"),
        "page_title": insp_res.get("page_title"),
        "detected_fields": [d.to_dict() for d in detected_objs],
        "field_mappings": mappings_dicts,
        "missing_required_fields": [m.to_dict() for m in map_res.missing_required_fields],
        "uncertain_mappings": [u.to_dict() for u in map_res.uncertain_mappings],
    }

    resume_payload: dict[str, Any] | None = None
    if resume is not None:
        try:
            fname, ftype, b64 = read_authorized_resume_base64(resume)
            file_flds = [f for f in raw_fields if f.get("field_type") == "file"]
            resume_payload = {
                "filename": fname,
                "file_type": ftype,
                "content_base64": b64,
                "field_key": file_flds[0].get("field_key") if file_flds else None,
                "locator_strategies": list(file_flds[0].get("locator_strategies") or [])
                if file_flds
                else [],
            }
        except BrowserAutomationError:
            resume_payload = None

    fill_items = _build_worker_fill_items(raw_fields, mappings_dicts, saved_answers)
    fill_res = await worker_fill_portal(
        session_id=str(session.id),
        target_url=session.target_url,
        portal_provider=session.ats_provider,
        fields=fill_items,
        resume_payload=resume_payload,
        keep_browser_open=open_interactive,
    )

    question_objs = extract_application_questions(
        detected_objs,
        map_res.mappings,
        session.normalized_payload or {},
        execution_results=list(fill_res.get("field_results") or []),
    )
    questions = [q.to_dict() for q in question_objs]
    # Apply previously saved candidate answers to extracted questions
    for q in questions:
        fk = str(q.get("field_key") or "")
        if fk in saved_answers and saved_answers[fk].strip():
            q["answer"] = saved_answers[fk].strip()
            q["answer_source"] = "candidate_provided"
            q["confirmed"] = True

    review_summary = compute_review_status(questions)
    diag["review"] = {
        "reviewed_at": datetime.now(UTC).isoformat(),
        "questions": questions,
        "summary": review_summary,
    }
    diag["execution"] = {
        "executed_at": datetime.now(UTC).isoformat(),
        "total_detected_fields": len(raw_fields),
        "filled_count": int(fill_res.get("filled_count", 0)),
        "verified_count": int(fill_res.get("verified_count", 0)),
        "skipped_count": int(fill_res.get("skipped_count", 0)),
        "failed_count": int(fill_res.get("failed_count", 0)),
        "resume_attachment": {
            "status": str(fill_res.get("resume_status") or "not_applicable"),
            "resume_id": str(resume.id) if resume else None,
            "filename": resume.filename if resume else None,
            "file_type": resume.file_type if resume else None,
            "reason": fill_res.get("resume_reason"),
        },
        "field_results": list(fill_res.get("field_results") or []),
    }
    session.diagnostic_metadata = diag
    has_missing = (
        len(map_res.missing_required_fields) > 0
        or int(review_summary.get("unanswered_required_count", 0)) > 0
    )
    session.status = (
        AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        if has_missing
        else AutofillSessionStatus.FIELDS_POPULATED.value
    )


async def _run_local_playwright_inspect_and_fill(
    *,
    session: AutofillSession,
    resume: Resume | None,
    resolve_dns: bool,
) -> None:
    """In-process Playwright inspect + fill fallback when AUTOFILL_ENABLED=True locally."""
    async with open_secure_browser_session(resolve_dns=resolve_dns) as browser_session:
        snapshot = await browser_session.navigate(session.target_url)
        detection = await detect_application_form_fields(
            browser_session,
            ats_provider=session.ats_provider,
            page_url=snapshot.final_url,
            page_title=snapshot.page_title,
            resolve_dns=resolve_dns,
        )
        map_res = map_form_fields_to_candidate(detection.fields, session.normalized_payload or {})
        fill_res = await execute_form_fill(
            browser_session.page,
            detected_fields=detection.fields,
            mappings=map_res.mappings,
            resume=resume,
        )
        diag = dict(session.diagnostic_metadata or {})
        diag["inspection"] = {
            "inspected_at": datetime.now(UTC).isoformat(),
            "status": "completed",
            "form_detected": detection.form_detected,
            "page_url": snapshot.final_url,
            "page_title": snapshot.page_title,
            "detected_fields": [f.to_dict() for f in detection.fields],
            "field_mappings": [m.to_dict() for m in map_res.mappings],
            "missing_required_fields": [m.to_dict() for m in map_res.missing_required_fields],
            "uncertain_mappings": [u.to_dict() for u in map_res.uncertain_mappings],
        }
        question_objs = extract_application_questions(
            detection.fields,
            map_res.mappings,
            session.normalized_payload or {},
            execution_results=[r.to_dict() for r in fill_res.field_results],
        )
        questions = [q.to_dict() for q in question_objs]
        review_summary = compute_review_status(questions)
        diag["review"] = {
            "reviewed_at": datetime.now(UTC).isoformat(),
            "questions": questions,
            "summary": review_summary,
        }
        diag["execution"] = {
            "executed_at": datetime.now(UTC).isoformat(),
            "total_detected_fields": fill_res.total_detected_fields,
            "filled_count": fill_res.filled_count,
            "verified_count": fill_res.verified_count,
            "skipped_count": fill_res.skipped_count,
            "failed_count": fill_res.failed_count,
            "resume_attachment": fill_res.resume_attachment.to_dict(),
            "field_results": [r.to_dict() for r in fill_res.field_results],
        }
        session.diagnostic_metadata = diag
        session.status = (
            AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
            if map_res.missing_required_fields or review_summary.get("unanswered_required_count")
            else AutofillSessionStatus.FIELDS_POPULATED.value
        )


async def apply_single_opportunity_answers(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: SingleApplicationAnswersRequest,
) -> SingleApplicationStateResponse:
    """Save candidate-supplied answers (including cover letter) & push to open worker portal."""
    session = await get_autofill_session_by_id(db, session_id, user)
    if session.status in (
        AutofillSessionStatus.CANCELLED.value,
        AutofillSessionStatus.SUBMITTED_VERIFIED.value,
        AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
    ):
        raise AutofillStateError(f"Session in status '{session.status}' cannot be modified.")

    now = datetime.now(UTC)
    diag = dict(session.diagnostic_metadata or {})
    prep = dict(diag.get("preparation") or {})
    saved = dict(prep.get("saved_answers") or {})
    for k, v in request.answers.items():
        ck = str(k).strip()
        if not ck:
            raise AnswerValidationError("Answer field key cannot be empty.")
        sv = "" if v is None else str(v).strip()
        if len(sv) > 5000:
            raise AnswerValidationError(f"Answer for '{ck}' exceeds 5000 character limit.")
        if sv:
            saved[ck] = sv
        else:
            saved.pop(ck, None)
    prep["saved_answers"] = saved
    if request.notes is not None:
        prep["notes"] = request.notes.strip() or None
    prep["updated_at"] = now.isoformat()
    diag["preparation"] = prep
    invalidate_submission_confirmation_on_diag(diag)
    sub = extract_submission_snapshot_dict(diag)
    if sub.get("verification_status") in (
        SubmissionVerificationStatus.VERIFICATION_PENDING.value,
        SubmissionVerificationStatus.SUBMISSION_FAILED.value,
    ):
        sub["verification_status"] = SubmissionVerificationStatus.PENDING.value
        diag["submission"] = sub

    insp = extract_inspection_snapshot(diag)
    rev = dict(diag.get("review") or {})
    questions = list(rev.get("questions") or [])
    for q in questions:
        fk = str(q.get("field_key") or "")
        lbl = str(q.get("label") or "").lower()
        if fk in saved:
            q["answer"] = saved[fk]
            q["answer_source"] = "candidate_provided"
            q["confirmed"] = True
        elif "cover" in lbl and "cover_letter" in saved:
            q["answer"] = saved["cover_letter"]
            q["answer_source"] = "candidate_provided"
            q["confirmed"] = True
    if questions:
        rev["questions"] = questions
        rev["summary"] = compute_review_status(questions)
        rev["reviewed_at"] = now.isoformat()
        diag["review"] = rev

    resume = None
    if session.resume_id is not None:
        resume = (
            await db.execute(select(Resume).where(Resume.id == session.resume_id))
        ).scalar_one_or_none()

    # Push newly supplied answers into active worker portal tab if configured & inspected
    if is_browser_worker_configured() and insp.get("form_detected"):
        raw_fields = list(insp.get("detected_fields") or [])
        mappings = list(insp.get("field_mappings") or [])
        fill_items = _build_worker_fill_items(raw_fields, mappings, saved)
        fill_res = await worker_fill_portal(
            session_id=str(session.id),
            target_url=session.target_url,
            portal_provider=session.ats_provider,
            fields=fill_items,
            resume_payload=None,
            keep_browser_open=True,
        )
        diag["execution"] = {
            "executed_at": now.isoformat(),
            "total_detected_fields": len(raw_fields),
            "filled_count": int(fill_res.get("filled_count", 0)),
            "verified_count": int(fill_res.get("verified_count", 0)),
            "skipped_count": int(fill_res.get("skipped_count", 0)),
            "failed_count": int(fill_res.get("failed_count", 0)),
            "resume_attachment": (diag.get("execution") or {}).get("resume_attachment"),
            "field_results": list(fill_res.get("field_results") or []),
        }

    session.diagnostic_metadata = diag
    review_sum = rev.get("summary") or {}
    unanswered_q = int(review_sum.get("unanswered_required_count", 0))
    session.status = (
        AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        if unanswered_q > 0
        else AutofillSessionStatus.CANDIDATE_REVIEW.value
    )
    session.updated_at = now
    await db.commit()
    await db.refresh(session)

    opp = (
        await db.execute(select(Opportunity).where(Opportunity.id == session.opportunity_id))
    ).scalar_one()
    existing_app = (
        await db.execute(
            select(Application).where(
                Application.candidate_profile_id == session.candidate_profile_id,
                Application.opportunity_id == session.opportunity_id,
            )
        )
    ).scalar_one_or_none()
    return _build_single_application_state(session, opp, resume, existing_app)


async def verify_single_opportunity_portal_submission(
    db: AsyncSession,
    session_id: uuid.UUID,
    user: User,
    request: VerifyPortalSubmissionRequest | None = None,
) -> SingleApplicationStateResponse:
    """
    Inspect live employer portal confirmation evidence AFTER user explicitly presses Submit.
    Updates tracked Application to APPLIED strictly when reliable confirmation is verified.
    """
    session = await get_autofill_session_by_id(db, session_id, user)
    if session.status == AutofillSessionStatus.CANCELLED.value:
        raise AutofillStateError("Cancelled session cannot be verified.")

    if not is_browser_worker_configured():
        raise AutofillDisabledError(
            "Live portal verification requires the standalone browser automation worker."
        )

    req = request or VerifyPortalSubmissionRequest()
    res = await worker_verify_portal_submission(
        session_id=str(session.id),
        target_url=session.target_url,
        portal_provider=session.ats_provider,
        wait_seconds=req.wait_seconds,
    )
    now = datetime.now(UTC)
    v_status = str(res.get("verification_status") or "submission_unknown")
    verified = bool(res.get("submitted_verified"))

    diag = dict(session.diagnostic_metadata or {})
    sub = extract_submission_snapshot_dict(diag)
    sub["verification_status"] = v_status
    sub["submitted_verified"] = verified
    sub["confirmation_reference"] = res.get("confirmation_reference")
    sub["confirmation_url"] = res.get("current_url")
    sub["evidence"] = list(res.get("evidence") or [])
    sub["errors"] = list(res.get("errors") or [])
    sub["manual_intervention_reason"] = res.get("manual_intervention_reason")
    sub["message"] = str(res.get("message") or "")

    if verified:
        sub["submitted_at"] = now.isoformat()
        tracked = await record_verified_application_tracking(
            db,
            session,
            submitted_at=now,
            confirmation_reference=res.get("confirmation_reference"),
            confirmation_url=res.get("current_url"),
        )
        sub["application_id"] = str(tracked.id)
        session.status = AutofillSessionStatus.SUBMITTED_VERIFIED.value
    elif v_status == "submission_unknown":
        session.status = AutofillSessionStatus.SUBMISSION_UNCERTAIN.value
    elif v_status == "submission_failed":
        session.status = AutofillSessionStatus.FAILED.value
    else:
        # verification_pending or manual_intervention_required
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value

    diag["submission"] = sub
    session.diagnostic_metadata = diag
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
    return _build_single_application_state(session, opp, resume, existing_app)
