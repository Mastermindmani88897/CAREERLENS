"""
Autofill Session Orchestration Service for Phase 27 (Phases 27.2 & 27.3).

Coordinates opportunity URL validation, ATS provider detection, candidate profile mapping,
Playwright browser inspection, form detection, field-to-candidate preview generation,
and idempotent session persistence.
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
    AutofillPrepareRequest,
    AutofillPreviewResponse,
    AutofillPreviewSummarySchema,
    DetectedFieldsResponse,
    DetectedFormFieldSchema,
    FieldMappingItemSchema,
    FieldMappingsResponse,
    MissingFieldItemSchema,
    MissingFieldsResponse,
    extract_inspection_snapshot,
)
from app.services.autofill.browser_manager import open_secure_browser_session
from app.services.autofill.exceptions import (
    AccessRestrictedError,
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
from app.services.autofill.field_mapper import map_form_fields_to_candidate
from app.services.autofill.form_detector import detect_application_form_fields
from app.services.autofill.payload_builder import build_normalized_autofill_payload
from app.services.autofill.provider_detector import detect_ats_provider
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
