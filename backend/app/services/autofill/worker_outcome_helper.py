"""Shared outcome mapping helpers for direct and outbound-polling browser workers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache
from app.models.autofill import AutofillSession
from app.models.candidate import Resume
from app.models.enums import ApplicationStatus, AutofillSessionStatus
from app.models.tracking import Application, ApplicationStatusHistory
from app.services.autofill.field_mapper import map_form_fields_to_candidate
from app.services.autofill.form_detector import (
    DetectedFormField,
    FieldLocatorStrategy,
    FieldOption,
)
from app.services.autofill.question_service import (
    compute_review_status,
    extract_application_questions,
)
from app.services.autofill.submission_service import SubmissionVerificationStatus


def build_detected_objects(raw_fields: list[dict[str, Any]]) -> list[DetectedFormField]:
    """Convert raw DOM control descriptors into DetectedFormField objects."""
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
    return detected_objs


def build_worker_fill_items(
    detected_fields: list[dict[str, Any]],
    mappings: list[dict[str, Any]],
    saved_answers: dict[str, str],
) -> list[dict[str, Any]]:
    """Construct verified WorkerFillItem list strictly from mapped profile/candidate answers."""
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


def apply_worker_inspection_result(
    session: AutofillSession,
    *,
    insp_res: dict[str, Any],
) -> tuple[bool, list[dict[str, Any]], list[DetectedFormField], Any]:
    """
    Persist portal inspection & candidate field mapping on AutofillSession.
    Returns (blocked_by_barrier, raw_fields, detected_objs, mapping_result).
    """
    diag = dict(session.diagnostic_metadata or {})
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
        return True, [], [], None

    raw_fields = list(insp_res.get("detected_fields") or [])
    detected_objs = build_detected_objects(raw_fields)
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
    session.diagnostic_metadata = diag
    return False, raw_fields, detected_objs, map_res


def apply_worker_fill_result(
    session: AutofillSession,
    *,
    resume: Resume | None,
    raw_fields: list[dict[str, Any]],
    detected_objs: list[DetectedFormField],
    map_res: Any,
    fill_res: dict[str, Any],
    saved_answers: dict[str, str],
) -> None:
    """Persist field execution outcomes, resume attachment state, and review questions."""
    diag = dict(session.diagnostic_metadata or {})
    now = datetime.now(UTC)
    if fill_res.get("blocked_by_barrier"):
        reason = str(fill_res.get("barrier_reason") or "Portal requires manual action.")
        diag_insp = dict(diag.get("inspection") or {})
        diag_insp["error_summary"] = reason
        diag["inspection"] = diag_insp
        session.diagnostic_metadata = diag
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
        return

    question_objs = extract_application_questions(
        detected_objs,
        map_res.mappings,
        session.normalized_payload or {},
        execution_results=list(fill_res.get("field_results") or []),
    )
    questions = [q.to_dict() for q in question_objs]
    for q in questions:
        fk = str(q.get("field_key") or "")
        lbl = str(q.get("label") or "").lower()
        if fk in saved_answers and saved_answers[fk].strip():
            q["answer"] = saved_answers[fk].strip()
            q["answer_source"] = "candidate_provided"
            q["confirmed"] = True
        elif (
            "cover" in lbl
            and "cover_letter" in saved_answers
            and saved_answers["cover_letter"].strip()
        ):
            q["answer"] = saved_answers["cover_letter"].strip()
            q["answer_source"] = "candidate_provided"
            q["confirmed"] = True

    review_summary = compute_review_status(questions)
    diag["review"] = {
        "reviewed_at": now.isoformat(),
        "questions": questions,
        "summary": review_summary,
    }
    diag["execution"] = {
        "executed_at": now.isoformat(),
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


async def record_verified_tracking_for_session(
    db: AsyncSession,
    session: AutofillSession,
    *,
    submitted_at: datetime,
    confirmation_reference: str | None,
    confirmation_url: str | None,
) -> Application:
    """Upgrade Application to APPLIED strictly after verified external submission evidence."""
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


async def apply_worker_verify_result(
    db: AsyncSession,
    session: AutofillSession,
    *,
    verify_res: dict[str, Any],
) -> None:
    """Persist portal verification result and update Application strictly on verified success."""
    now = datetime.now(UTC)
    v_status = str(verify_res.get("verification_status") or "submission_unknown")
    verified = bool(verify_res.get("submitted_verified"))

    diag = dict(session.diagnostic_metadata or {})
    raw_sub = diag.get("submission")
    sub = dict(raw_sub) if isinstance(raw_sub, dict) else {}
    sub["verification_status"] = v_status
    sub["submitted_verified"] = verified
    sub["confirmation_reference"] = verify_res.get("confirmation_reference")
    sub["confirmation_url"] = verify_res.get("current_url")
    sub["evidence"] = list(verify_res.get("evidence") or [])
    sub["errors"] = list(verify_res.get("errors") or [])
    sub["manual_intervention_reason"] = verify_res.get("manual_intervention_reason")
    sub["message"] = str(verify_res.get("message") or "")

    if verified:
        sub["submitted_at"] = now.isoformat()
        tracked = await record_verified_tracking_for_session(
            db,
            session,
            submitted_at=now,
            confirmation_reference=verify_res.get("confirmation_reference"),
            confirmation_url=verify_res.get("current_url"),
        )
        sub["application_id"] = str(tracked.id)
        session.status = AutofillSessionStatus.SUBMITTED_VERIFIED.value
    elif v_status == SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value:
        session.status = AutofillSessionStatus.SUBMISSION_UNCERTAIN.value
    elif v_status == SubmissionVerificationStatus.SUBMISSION_FAILED.value:
        session.status = AutofillSessionStatus.FAILED.value
    else:
        session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value

    diag["submission"] = sub
    session.diagnostic_metadata = diag
    session.updated_at = now
