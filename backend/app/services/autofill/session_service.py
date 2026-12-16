"""
Autofill Session Orchestration Service for Phase 27 (Phases 27.2, 27.3, 27.4 & 27.5).

Coordinates opportunity URL validation, ATS provider detection, candidate profile mapping,
Playwright browser inspection, automated form population (strictly without submission),
missing-question review & verified answer draft persistence, and idempotent session persistence.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.logging import get_logger
from app.models.autofill import AutofillSession
from app.models.candidate import CandidateProfile, Resume
from app.models.enums import ATSProvider, AutofillSessionStatus
from app.models.opportunity import Opportunity
from app.models.user import User
from app.schemas.autofill import (
    ApplicationQuestionSchema,
    ApplicationQuestionsResponse,
    AutofillExecutionResponse,
    AutofillPrepareRequest,
    AutofillPreviewResponse,
    AutofillPreviewSummarySchema,
    ConfirmAnswersRequest,
    DetectedFieldsResponse,
    DetectedFormFieldSchema,
    ExecutionFieldResultsResponse,
    ExecutionSummaryResponse,
    ExecutionSummarySchema,
    FieldExecutionResultSchema,
    FieldMappingItemSchema,
    FieldMappingsResponse,
    MissingFieldItemSchema,
    MissingFieldsResponse,
    ResumeAttachmentResultSchema,
    ReviewSummaryResponse,
    ReviewSummarySchema,
    SaveAnswersRequest,
    SuggestedAnswerItemSchema,
    SuggestedAnswersResponse,
    UpdateSingleAnswerRequest,
    extract_execution_snapshot,
    extract_inspection_snapshot,
    extract_review_snapshot,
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
    """Cancel an active autofill session."""
    session = await get_autofill_session_by_id(db, session_id, user)
    if session.status == AutofillSessionStatus.SUBMITTED_VERIFIED.value:
        raise AutofillStateError("Cannot cancel an already verified submitted session.")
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
