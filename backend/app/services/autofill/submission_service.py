"""
Phase 27.6 User-Confirmed Application Submission & Verification Engine.

Implements:
- Comprehensive final readiness validation across inspection, form execution,
  resume attachment, uncertain mappings, and confirmed screening answers.
- Canonical candidate payload & review snapshot hashing so confirmations bind
  strictly to reviewed state and invalidate automatically on edits.
- Controlled external ATS submission (Greenhouse and Lever) via SecureBrowserSession
  with live form sync, Submit button verification, zero CAPTCHA/auth bypass, and
  trustworthy post-submission evidence verification.
- Safe handling of post-click timeouts/crashes as `submission_unknown` to prevent
  accidental duplicate applications.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.models.autofill import AutofillSession
from app.models.candidate import Resume
from app.models.enums import ApplicationStatus, ATSProvider, AutofillSessionStatus
from app.models.tracking import Application
from app.services.autofill.browser_manager import (
    detect_access_barriers,
    open_secure_browser_session,
)
from app.services.autofill.exceptions import (
    AccessRestrictedError,
    BrowserAutomationError,
    FormInspectionError,
    InvalidURLError,
    ProhibitedDestinationError,
    UnsupportedProviderError,
)
from app.services.autofill.field_mapper import FieldMappingItem, map_form_fields_to_candidate
from app.services.autofill.form_detector import (
    DetectedFormField,
    detect_application_form_fields,
)
from app.services.autofill.form_filler import execute_form_fill
from app.services.autofill.question_service import compute_review_status, is_answer_present
from app.services.autofill.url_validator import validate_external_application_url

logger = get_logger("autofill.submission")

_CONFIRMATION_TTL_MINUTES = 15

_SUBMIT_LABEL_REGEX = re.compile(
    r"\b(submit\s*application|submit\s*your\s*application|send\s*application|"
    r"complete\s*application|apply\s*now|submit)\b",
    re.IGNORECASE,
)

_MULTISTEP_BUTTON_REGEX = re.compile(
    r"\b(next|continue|step\s+\d+\s+of\s+\d+|save\s+and\s+continue)\b",
    re.IGNORECASE,
)

_CONFIRMATION_TEXT_MARKERS = (
    "thank you for applying",
    "thanks for applying",
    "application has been received",
    "we have received your application",
    "your application has been submitted",
    "your application was submitted",
    "application submitted",
    "successfully applied",
    "thank you for your interest",
)

_VALIDATION_ERROR_MARKERS = (
    "this field is required",
    "please fill out this field",
    "please enter a valid",
    "missing required",
    "there was a problem with your submission",
    "please correct the errors below",
    "required field",
)

_CONFIRMATION_REF_REGEX = re.compile(
    r"(?:confirmation|application|reference|tracking)\s+(?:id|number|code|reference|ref|#)\s*"
    r"[:#]\s*((?=[A-Z0-9\-_]*\d)[A-Z0-9][A-Z0-9\-_]{4,31})",
    re.IGNORECASE,
)


class SubmissionVerificationStatus(StrEnum):
    """Granular Phase 27.6 submission and post-submit verification outcomes."""

    PENDING = "pending"
    SUBMITTING = "submitting"
    SUBMITTED_VERIFIED = "submitted_verified"
    SUBMISSION_FAILED = "submission_failed"
    VERIFICATION_PENDING = "verification_pending"
    MANUAL_INTERVENTION_REQUIRED = "manual_intervention_required"
    SUBMISSION_UNKNOWN = "submission_unknown"


@dataclass(frozen=True)
class ReadinessCheckItem:
    """Single readiness verification gate evaluated before confirmation/submission."""

    check: str
    passed: bool
    message: str
    severity: str = "blocking"  # "blocking" | "warning"

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "passed": self.passed,
            "message": self.message,
            "severity": self.severity,
        }


@dataclass
class ReadinessValidationResult:
    """Aggregated final readiness verification outcome."""

    ready: bool
    checks: list[ReadinessCheckItem] = field(default_factory=list)
    blocking_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checked_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "checks": [c.to_dict() for c in self.checks],
            "blocking_reasons": self.blocking_reasons,
            "warnings": self.warnings,
            "checked_at": self.checked_at,
        }


@dataclass
class SubmissionExecutionOutcome:
    """Result returned by controlled Playwright submission & verification."""

    verification_status: str
    submitted_verified: bool
    session_status: str
    submitted_at: str | None = None
    confirmation_reference: str | None = None
    confirmation_url: str | None = None
    evidence: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    manual_intervention_reason: str | None = None
    message: str = ""
    retry_allowed: bool = False


def extract_submission_snapshot(diagnostic_metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Safely extract Phase 27.6 submission/confirmation snapshot from diagnostic_metadata."""
    meta = diagnostic_metadata or {}
    raw = meta.get("submission")
    return dict(raw) if isinstance(raw, dict) else {}


def invalidate_submission_confirmation_on_diag(diag: dict[str, Any]) -> None:
    """
    Invalidate any previously issued final submission confirmation when inspected fields,
    populated inputs, or screening answers change.
    """
    sub = diag.get("submission")
    if isinstance(sub, dict) and sub.get("confirmation"):
        sub["confirmation"] = None
        if sub.get("verification_status") in (None, SubmissionVerificationStatus.PENDING.value):
            sub["verification_status"] = SubmissionVerificationStatus.PENDING.value
        sub["confirmation_invalidated_at"] = datetime.now(UTC).isoformat()


def compute_readiness_hash(session: AutofillSession) -> str:
    """
    Compute deterministic SHA-256 fingerprint binding an explicit confirmation to
    the exact reviewed session URL, resume, candidate payload, and confirmed answers.
    """
    diag = session.diagnostic_metadata or {}
    review = diag.get("review") if isinstance(diag.get("review"), dict) else {}
    questions = review.get("questions") if isinstance(review.get("questions"), list) else []
    canonical_answers = [
        {
            "field_key": q.get("field_key"),
            "answer": q.get("answer"),
            "confirmed": bool(q.get("confirmed", False)),
        }
        for q in sorted(
            [item for item in questions if isinstance(item, dict)],
            key=lambda x: str(x.get("field_key") or ""),
        )
    ]
    envelope = {
        "session_id": str(session.id),
        "target_url": session.target_url,
        "resume_id": str(session.resume_id) if session.resume_id else None,
        "normalized_payload": session.normalized_payload or {},
        "answers": canonical_answers,
    }
    encoded = json.dumps(envelope, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def is_confirmation_active(
    session: AutofillSession,
    user_id: uuid.UUID,
    *,
    confirmation_id: str | None = None,
) -> tuple[bool, str | None, dict[str, Any] | None]:
    """
    Verify server-side whether session currently holds a valid, unexpired explicit
    confirmation belonging to the authenticated user and matching current reviewed state.
    """
    sub = extract_submission_snapshot(session.diagnostic_metadata)
    conf = sub.get("confirmation")
    if not isinstance(conf, dict) or not conf.get("confirmed"):
        return False, "Explicit user submission confirmation has not been recorded.", None

    if str(conf.get("confirmed_by_user_id")) != str(user_id):
        return False, "Confirmation owner does not match the authenticated candidate.", None

    if str(conf.get("session_id")) != str(session.id):
        return False, "Confirmation does not belong to this autofill session.", None

    if confirmation_id and str(conf.get("confirmation_id")) != confirmation_id:
        return False, "Provided confirmation_id does not match the active confirmation.", None

    exp_raw = conf.get("expires_at")
    if exp_raw:
        try:
            exp_dt = datetime.fromisoformat(str(exp_raw))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=UTC)
            if exp_dt <= datetime.now(UTC):
                return (
                    False,
                    "Submission confirmation has expired; please review and confirm again.",
                    conf,
                )
        except ValueError:
            return False, "Confirmation expiration timestamp is malformed.", conf

    expected_hash = compute_readiness_hash(session)
    if str(conf.get("readiness_hash") or "") != expected_hash:
        return (
            False,
            "Session answers or resume changed after confirmation; please confirm again.",
            conf,
        )

    return True, None, conf


def validate_submission_readiness(
    session: AutofillSession,
    *,
    owner_user_id: uuid.UUID,
    session_owner_user_id: uuid.UUID,
    existing_application: Application | None = None,
    resolve_dns: bool = False,
) -> ReadinessValidationResult:
    """
    Validate all mandatory readiness preconditions before permitting explicit confirmation
    or external ATS submission.
    """
    checks: list[ReadinessCheckItem] = []
    blocking: list[str] = []
    warnings: list[str] = []

    def add_check(check: str, passed: bool, message: str, *, severity: str = "blocking") -> None:
        checks.append(
            ReadinessCheckItem(check=check, passed=passed, message=message, severity=severity)
        )
        if not passed:
            if severity == "warning":
                warnings.append(message)
            else:
                blocking.append(message)

    # 1. Session ownership
    owned = owner_user_id == session_owner_user_id
    add_check(
        "session_ownership",
        owned,
        "Session belongs to authenticated candidate."
        if owned
        else "Session ownership verification failed.",
    )

    # 2. Active non-expired, non-cancelled, not-already-submitted state
    now = datetime.now(UTC)
    expires_at = session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    is_expired = expires_at <= now
    sub_snap = extract_submission_snapshot(session.diagnostic_metadata)
    ver_status = str(sub_snap.get("verification_status") or "")

    not_already_submitted = (
        session.status != AutofillSessionStatus.SUBMITTED_VERIFIED.value
        and ver_status != SubmissionVerificationStatus.SUBMITTED_VERIFIED.value
    )
    add_check(
        "not_already_submitted",
        not_already_submitted,
        "Application has not yet been externally submitted."
        if not_already_submitted
        else "This autofill session has already been submitted and verified.",
    )

    active_state_ok = (
        session.status
        not in (
            AutofillSessionStatus.CANCELLED.value,
            AutofillSessionStatus.ASSISTANT_LAUNCHED.value,
            AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
        )
        and not is_expired
    )
    if is_expired:
        state_msg = "Autofill session has expired; prepare a fresh session before submitting."
    elif session.status == AutofillSessionStatus.CANCELLED.value:
        state_msg = "Autofill session was cancelled."
    elif session.status == AutofillSessionStatus.ASSISTANT_LAUNCHED.value:
        state_msg = "Autofill browser automation is currently in progress."
    elif session.status == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value:
        state_msg = "Previous submission outcome is unknown; verify externally before retrying."
    else:
        state_msg = "Session is active and within its valid window."
    add_check("session_active_state", active_state_ok, state_msg)

    # Duplicate tracking check against prior external/manual APPLIED record
    if (
        existing_application is not None
        and existing_application.status != ApplicationStatus.SAVED
        and not_already_submitted
    ):
        add_check(
            "no_duplicate_application",
            False,
            f"Candidate already has a tracked application ({existing_application.status.value}) "
            "for this opportunity.",
        )
    else:
        add_check(
            "no_duplicate_application",
            True,
            "No conflicting application submission exists for this opportunity.",
        )

    # 3. Valid ATS URL and supported provider
    provider_supported = session.ats_provider in (
        ATSProvider.GREENHOUSE.value,
        ATSProvider.LEVER.value,
    )
    url_ok = False
    url_msg = "External application URL is valid for supported ATS submission."
    if not provider_supported:
        url_msg = (
            f"ATS provider '{session.ats_provider}' is not supported for automated submission."
        )
    else:
        try:
            validate_external_application_url(session.target_url, resolve_dns=resolve_dns)
            url_ok = True
        except (InvalidURLError, UnsupportedProviderError, ProhibitedDestinationError) as exc:
            url_msg = exc.message
    add_check("ats_url_valid", url_ok, url_msg)

    # 4. Inspected form & detected fields
    diag = session.diagnostic_metadata or {}
    insp = diag.get("inspection") if isinstance(diag.get("inspection"), dict) else {}
    detected_fields: list[dict[str, Any]] = [
        f for f in (insp.get("detected_fields") or []) if isinstance(f, dict)
    ]
    field_mappings: list[dict[str, Any]] = [
        m for m in (insp.get("field_mappings") or []) if isinstance(m, dict)
    ]
    form_inspected = bool(insp.get("form_detected")) and len(detected_fields) > 0
    add_check(
        "form_inspected",
        form_inspected,
        "External ATS application form has been inspected and fields detected."
        if form_inspected
        else "External application form must be inspected with detected fields before submission.",
    )

    # 5. Form execution & required field population
    exec_snap = diag.get("execution") if isinstance(diag.get("execution"), dict) else {}
    exec_results: list[dict[str, Any]] = [
        r for r in (exec_snap.get("field_results") or []) if isinstance(r, dict)
    ]
    exec_by_key = {str(r.get("field_key")): r for r in exec_results if r.get("field_key")}

    review_snap = diag.get("review") if isinstance(diag.get("review"), dict) else {}
    review_questions: list[dict[str, Any]] = [
        q for q in (review_snap.get("questions") or []) if isinstance(q, dict)
    ]
    review_by_key = {str(q.get("field_key")): q for q in review_questions if q.get("field_key")}
    review_summary = (
        compute_review_status(review_questions) if review_questions else compute_review_status([])
    )

    execution_ran = bool(exec_snap) and len(exec_results) > 0
    add_check(
        "required_fields_populated",
        execution_ran,
        "Automated form population has executed for detected fields."
        if execution_ran
        else "Automated form filling must run before confirmation and submission.",
    )

    # 6. Required resume attachment succeeded
    file_fields = [f for f in detected_fields if f.get("field_type") == "file"]
    required_resume = any(bool(f.get("required")) for f in file_fields)
    resume_att = (
        exec_snap.get("resume_attachment")
        if isinstance(exec_snap.get("resume_attachment"), dict)
        else {}
    )
    att_status = str(resume_att.get("status") or "not_applicable")
    resume_ok = (not required_resume) or (att_status in ("attached_verified", "attached"))
    if required_resume and not resume_ok:
        att_reason = resume_att.get("reason") or f"Resume attachment status is '{att_status}'."
        add_check(
            "required_resume_attached", False, f"Required resume upload not ready: {att_reason}"
        )
    else:
        add_check(
            "required_resume_attached",
            True,
            "Required resume attachment succeeded."
            if required_resume
            else "No required resume upload control on form.",
        )

    # 7 & 8. Required screening questions answered & confirmed
    unanswered_req = int(review_summary.get("unanswered_required_count", 0))
    all_req_answered = bool(review_summary.get("all_required_answered", True))
    all_req_confirmed = bool(review_summary.get("all_required_confirmed", True))

    add_check(
        "required_questions_answered",
        all_req_answered,
        "All required screening/application questions have answers."
        if all_req_answered
        else f"{unanswered_req} required screening question(s) remain unanswered.",
    )
    add_check(
        "required_questions_confirmed",
        all_req_answered and all_req_confirmed,
        "All required screening answers have been confirmed by the candidate."
        if (all_req_answered and all_req_confirmed)
        else "All required application answers must be marked confirmed before submission.",
    )

    # 9. No unresolved uncertain mappings remain
    unresolved_uncertain: list[str] = []
    for m in field_mappings:
        fk = str(m.get("field_key") or "")
        lbl = str(m.get("label") or fk)
        if m.get("mapping_status") == "uncertain" or m.get("requires_review"):
            rq = review_by_key.get(fk)
            if rq is None or not rq.get("confirmed"):
                unresolved_uncertain.append(lbl)
    add_check(
        "no_unresolved_uncertain_mappings",
        len(unresolved_uncertain) == 0,
        "All uncertain field mappings have been reviewed and resolved."
        if not unresolved_uncertain
        else (
            "Unresolved uncertain mapping(s) require candidate confirmation: "
            f"{', '.join(unresolved_uncertain)}."
        ),
    )

    # 10. No required field is missing (populated in DOM OR covered by confirmed review OR resume)
    missing_req_labels: list[str] = []
    for f in detected_fields:
        if not f.get("required") or f.get("field_type") in ("submit", "button", "reset", "image"):
            continue
        fk = str(f.get("field_key") or "")
        lbl = str(f.get("label") or fk)
        if f.get("field_type") == "file":
            if not resume_ok:
                missing_req_labels.append(lbl)
            continue
        ex_item = exec_by_key.get(fk)
        ex_ok = ex_item is not None and ex_item.get("status") in ("filled", "verified")
        rq_item = review_by_key.get(fk)
        rq_ok = (
            rq_item is not None
            and is_answer_present(rq_item.get("answer"))
            and bool(rq_item.get("confirmed"))
        )
        if not (ex_ok or rq_ok):
            missing_req_labels.append(lbl)

    add_check(
        "no_missing_required_fields",
        len(missing_req_labels) == 0,
        "All required application fields are populated or confirmed."
        if not missing_req_labels
        else f"Missing or unconfirmed required field(s): {', '.join(missing_req_labels)}.",
    )

    # Non-blocking warning if optional mapped fields failed verification
    failed_optional = [
        str(r.get("label") or r.get("field_key"))
        for r in exec_results
        if r.get("status") == "failed"
        and str(r.get("label") or r.get("field_key")) not in missing_req_labels
    ]
    if failed_optional:
        add_check(
            "optional_fields_warning",
            False,
            f"Some optional field(s) failed automated population: {', '.join(failed_optional)}.",
            severity="warning",
        )

    return ReadinessValidationResult(
        ready=len(blocking) == 0,
        checks=checks,
        blocking_reasons=blocking,
        warnings=warnings,
    )


def build_confirmed_execution_mappings(
    detected_fields: list[DetectedFormField],
    normalized_payload: dict[str, Any],
    review_questions: list[dict[str, Any]],
) -> list[FieldMappingItem]:
    """
    Build final live-submission mappings combining verified candidate profile mappings
    with candidate-confirmed review answers (never inventing unconfirmed answers).
    """
    base_result = map_form_fields_to_candidate(detected_fields, normalized_payload)
    review_by_key = {str(q.get("field_key")): q for q in review_questions if q.get("field_key")}

    merged: list[FieldMappingItem] = []
    for item in base_result.mappings:
        rq = review_by_key.get(item.field_key)
        if rq is not None and rq.get("confirmed") and is_answer_present(rq.get("answer")):
            merged.append(
                FieldMappingItem(
                    field_key=item.field_key,
                    label=item.label,
                    field_type=item.field_type,
                    required=item.required,
                    candidate_source=str(rq.get("answer_source") or "candidate_provided"),
                    mapped_value=rq.get("answer"),
                    confidence="high",
                    mapping_status="mapped",
                    requires_review=False,
                    reason="Applied candidate-confirmed review answer.",
                )
            )
        else:
            merged.append(item)
    return merged


async def _find_submit_control(page: Any, ats_provider: str) -> tuple[Any | None, str | None]:
    """
    Locate the genuine provider-supported Submit control without using hidden/undocumented
    endpoints. Returns (locator, error_or_multistep_reason).
    """
    provider_selectors = (
        ["button[data-qa='btn-submit']", "button[type='submit']", "input[type='submit']"]
        if ats_provider == ATSProvider.LEVER.value
        else [
            "#submit_app",
            "[data-testid='submit-button']",
            "button[type='submit']",
            "input[type='submit']",
        ]
    )

    candidates: list[Any] = []
    if hasattr(page, "get_by_role"):
        try:
            candidates.append(page.get_by_role("button", name=_SUBMIT_LABEL_REGEX))
        except Exception:
            pass
    if hasattr(page, "locator"):
        for sel in provider_selectors:
            try:
                candidates.append(page.locator(sel))
            except Exception:
                continue

    for cand in candidates:
        if cand is None:
            continue
        try:
            cnt = await cand.count()
            if cnt >= 1:
                btn = cand.first
                # Verify control text does not represent a multi-step wizard Next/Continue step
                label_text = ""
                try:
                    if hasattr(btn, "inner_text"):
                        label_text = str(await btn.inner_text() or "").strip()
                    if not label_text and hasattr(btn, "get_attribute"):
                        label_text = str(await btn.get_attribute("value") or "").strip()
                except Exception:
                    label_text = ""

                if (
                    label_text
                    and _MULTISTEP_BUTTON_REGEX.search(label_text)
                    and not _SUBMIT_LABEL_REGEX.search(label_text)
                ):
                    return (
                        None,
                        f"Multi-step application wizard detected ('{label_text}'); "
                        "manual completion required.",
                    )

                try:
                    if await btn.is_disabled():
                        return (
                            None,
                            "Submit button disabled by form validation; "
                            "manual intervention required.",
                        )
                except Exception:
                    pass
                return btn, None
        except Exception:
            continue

    # Detect multi-step wizard buttons if no submit control found
    if hasattr(page, "get_by_role"):
        try:
            next_btn = page.get_by_role("button", name=_MULTISTEP_BUTTON_REGEX)
            if await next_btn.count() >= 1:
                return (
                    None,
                    "External ATS requires an interactive multi-step workflow; "
                    "manual completion required.",
                )
        except Exception:
            pass

    return None, "Could not locate an active external Submit Application control on the page."


async def _collect_page_text_and_errors(page: Any) -> tuple[str, list[str]]:
    """Safely inspect visible confirmation or validation text from page."""
    body_text = ""
    try:
        body_text = str(
            await page.evaluate("() => (document.body && document.body.innerText) || ''") or ""
        )
    except Exception:
        try:
            if hasattr(page, "locator"):
                body_loc = page.locator("body")
                if await body_loc.count() >= 1:
                    body_text = str(await body_loc.first.inner_text() or "")
        except Exception:
            body_text = ""

    validation_errors: list[str] = []
    if hasattr(page, "locator"):
        for err_sel in (
            "[aria-invalid='true']",
            ".field-error",
            ".application-error",
            ".error-message",
            "[role='alert']",
        ):
            try:
                err_loc = page.locator(err_sel)
                cnt = await err_loc.count()
                if cnt >= 1 and hasattr(err_loc.first, "inner_text"):
                    txt = str(await err_loc.first.inner_text() or "").strip()
                    if txt and txt not in validation_errors:
                        validation_errors.append(txt[:200])
            except Exception:
                continue

    return body_text, validation_errors


async def verify_submission_outcome(
    page: Any,
    ats_provider: str,
    pre_submit_url: str,
) -> SubmissionExecutionOutcome:
    """
    Verify post-submission evidence strictly. Never trusts a bare Submit click;
    requires provider-supported confirmation URL or confirmation DOM/message.
    """
    now_iso = datetime.now(UTC).isoformat()
    final_url = str(getattr(page, "url", pre_submit_url) or pre_submit_url)

    # 1. Check for post-click CAPTCHA or auth challenge
    barrier = await detect_access_barriers(page)
    if barrier.blocked:
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.MANUAL_INTERVENTION_REQUIRED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value,
            confirmation_url=final_url,
            manual_intervention_reason=barrier.reason
            or "External ATS requested interactive security verification after submit.",
            message=barrier.reason
            or (
                "Manual verification (CAPTCHA/login) required on external ATS "
                "before submission can finish."
            ),
            retry_allowed=False,
        )

    body_text, dom_errors = await _collect_page_text_and_errors(page)
    lower_body = body_text.lower()
    lower_url = final_url.lower()

    # 2. Check provider confirmation DOM selectors
    dom_confirmation_texts: list[str] = []
    conf_dom_id: str | None = None
    conf_selectors = (
        [".posting-apply-confirmation", "[data-qa='msg-submit-success']", "#confirmation"]
        if ats_provider == ATSProvider.LEVER.value
        else [
            "#application_confirmation",
            ".confirmation",
            "[data-testid='application-confirmation']",
        ]
    )
    if hasattr(page, "locator"):
        for sel in conf_selectors:
            try:
                loc = page.locator(sel)
                if await loc.count() >= 1:
                    txt = str(await loc.first.inner_text() or "").strip()
                    if txt:
                        dom_confirmation_texts.append(txt[:250])
                    if hasattr(loc.first, "get_attribute"):
                        cid = await loc.first.get_attribute("data-confirmation-id")
                        if cid:
                            conf_dom_id = str(cid).strip()
            except Exception:
                continue

    # 3. Check explicit validation failures
    text_validation_hits = [m for m in _VALIDATION_ERROR_MARKERS if m in lower_body]
    if dom_errors or text_validation_hits:
        combined_errors = dom_errors or [
            f"External ATS validation failed ({text_validation_hits[0]})."
        ]
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.FAILED.value,
            confirmation_url=final_url,
            errors=combined_errors,
            message="External ATS rejected form submission due to validation error(s).",
            retry_allowed=True,
        )

    # 4. Evaluate trustworthy confirmation signals
    evidence: list[str] = []
    if ats_provider == ATSProvider.GREENHOUSE.value and any(
        tok in lower_url for tok in ("/confirmation", "thank_you", "thanks")
    ):
        evidence.append("Greenhouse redirected to confirmation URL.")
    elif ats_provider == ATSProvider.LEVER.value and any(
        tok in lower_url for tok in ("/thanks", "/confirmation", "submitted=true")
    ):
        evidence.append("Lever redirected to confirmation URL.")

    if dom_confirmation_texts:
        evidence.append(f"Provider confirmation banner detected: {dom_confirmation_texts[0][:140]}")

    for phrase in _CONFIRMATION_TEXT_MARKERS:
        if phrase in lower_body:
            evidence.append(f"Confirmation message matched: '{phrase}'")
            break

    # Extract confirmation reference if present
    conf_ref = conf_dom_id
    if not conf_ref:
        ref_match = _CONFIRMATION_REF_REGEX.search(body_text)
        if ref_match:
            conf_ref = ref_match.group(1).strip()

    if evidence:
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMITTED_VERIFIED.value,
            submitted_verified=True,
            session_status=AutofillSessionStatus.SUBMITTED_VERIFIED.value,
            submitted_at=now_iso,
            confirmation_reference=conf_ref,
            confirmation_url=final_url,
            evidence=evidence,
            message=(
                "External application submission verified via provider confirmation."
                + (f" Reference: {conf_ref}" if conf_ref else "")
            ),
            retry_allowed=False,
        )

    # Ambiguous / unverified response after clicking Submit -> NEVER mark submitted_verified!
    return SubmissionExecutionOutcome(
        verification_status=SubmissionVerificationStatus.VERIFICATION_PENDING.value,
        submitted_verified=False,
        session_status=AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
        confirmation_url=final_url,
        evidence=["Submit control activated, but no provider confirmation evidence was detected."],
        message=(
            "Submit action ran, but external confirmation could not be verified. "
            "Check your email or ATS portal before retrying to avoid duplicate applications."
        ),
        retry_allowed=False,
    )


async def execute_controlled_ats_submission(
    *,
    session: AutofillSession,
    resume: Resume | None,
    canonical_url: str,
    headless: bool | None = None,
    resolve_dns: bool = True,
    upload_dir: str | None = None,
) -> SubmissionExecutionOutcome:
    """
    Open an isolated SecureBrowserSession, re-verify URL and barriers, populate
    live fields including candidate-confirmed review answers + resume, locate and
    activate the intended Submit control, and verify external confirmation evidence.
    """
    diag = session.diagnostic_metadata or {}
    review = diag.get("review") if isinstance(diag.get("review"), dict) else {}
    review_questions: list[dict[str, Any]] = [
        q for q in (review.get("questions") or []) if isinstance(q, dict)
    ]

    clicked_submit = False

    try:
        async with open_secure_browser_session(
            headless=headless,
            resolve_dns=resolve_dns,
        ) as browser_session:
            snapshot = await browser_session.navigate(canonical_url)
            page = browser_session.page

            detection = await detect_application_form_fields(
                browser_session,
                ats_provider=session.ats_provider,
                page_url=snapshot.final_url,
                page_title=snapshot.page_title,
                resolve_dns=resolve_dns,
            )

            merged_mappings = build_confirmed_execution_mappings(
                detection.fields,
                session.normalized_payload or {},
                review_questions,
            )

            fill_result = await execute_form_fill(
                page,
                detected_fields=detection.fields,
                field_mappings=merged_mappings,
                resume=resume,
                candidate_profile_id=session.candidate_profile_id,
                overwrite_existing=True,
                upload_dir=upload_dir or settings.RESUME_UPLOAD_DIR,
            )

            # Check required file upload and required field failures prior to clicking Submit
            file_required = any(f.required and f.field_type == "file" for f in detection.fields)
            if file_required and fill_result.resume_attachment.status not in (
                "attached_verified",
                "attached",
            ):
                return SubmissionExecutionOutcome(
                    verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
                    submitted_verified=False,
                    session_status=AutofillSessionStatus.FAILED.value,
                    errors=[
                        fill_result.resume_attachment.reason
                        or "Required resume attachment failed on live form."
                    ],
                    message=(
                        "Blocked submission because required resume attachment failed on ATS form."
                    ),
                    retry_allowed=True,
                )

            failed_required = [
                r
                for r in fill_result.field_results
                if r.status == "failed"
                and any(f.field_key == r.field_key and f.required for f in detection.fields)
            ]
            if failed_required:
                return SubmissionExecutionOutcome(
                    verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
                    submitted_verified=False,
                    session_status=AutofillSessionStatus.FAILED.value,
                    errors=[
                        f"Required field '{r.label}' failed to populate ({r.reason or 'error'})."
                        for r in failed_required
                    ],
                    message=(
                        "Blocked submission because required form field(s) could not be populated."
                    ),
                    retry_allowed=True,
                )

            # Re-check barriers right before submit
            barrier_pre = await detect_access_barriers(page)
            if barrier_pre.blocked:
                return SubmissionExecutionOutcome(
                    verification_status=SubmissionVerificationStatus.MANUAL_INTERVENTION_REQUIRED.value,
                    submitted_verified=False,
                    session_status=AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value,
                    manual_intervention_reason=barrier_pre.reason
                    or "CAPTCHA or authentication gate detected.",
                    message=barrier_pre.reason
                    or "Manual completion required due to external access restriction.",
                    retry_allowed=False,
                )

            submit_btn, control_issue = await _find_submit_control(page, session.ats_provider)
            if submit_btn is None:
                is_manual = bool(control_issue and "manual" in control_issue.lower())
                return SubmissionExecutionOutcome(
                    verification_status=(
                        SubmissionVerificationStatus.MANUAL_INTERVENTION_REQUIRED.value
                        if is_manual
                        else SubmissionVerificationStatus.SUBMISSION_FAILED.value
                    ),
                    submitted_verified=False,
                    session_status=(
                        AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
                        if is_manual
                        else AutofillSessionStatus.FAILED.value
                    ),
                    manual_intervention_reason=control_issue if is_manual else None,
                    errors=[control_issue] if (control_issue and not is_manual) else [],
                    message=control_issue or "Submit control unavailable.",
                    retry_allowed=not is_manual,
                )

            # Click the verified Submit control
            clicked_submit = True
            await submit_btn.click(timeout=settings.AUTOFILL_NAVIGATION_TIMEOUT_MS)

            # Bounded settle wait for confirmation navigation or validation errors
            try:
                if hasattr(page, "wait_for_load_state"):
                    await page.wait_for_load_state(
                        "networkidle",
                        timeout=min(6000, settings.AUTOFILL_NAVIGATION_TIMEOUT_MS),
                    )
            except Exception:
                pass

            # Re-validate destination URL if page navigated
            current_url = str(getattr(page, "url", snapshot.final_url) or snapshot.final_url)
            validate_external_application_url(current_url, resolve_dns=resolve_dns)

            return await verify_submission_outcome(page, session.ats_provider, snapshot.final_url)

    except AccessRestrictedError as exc:
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.MANUAL_INTERVENTION_REQUIRED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value,
            manual_intervention_reason=exc.message,
            message=exc.message,
            retry_allowed=False,
        )
    except (
        FormInspectionError,
        BrowserAutomationError,
        InvalidURLError,
        ProhibitedDestinationError,
        UnsupportedProviderError,
    ) as exc:
        if clicked_submit:
            logger.warning(
                "[autofill.submission] Post-submit ambiguous error on %s (%s): %s",
                session.id,
                session.ats_provider,
                type(exc).__name__,
            )
            return SubmissionExecutionOutcome(
                verification_status=SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value,
                submitted_verified=False,
                session_status=AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
                errors=[exc.message],
                message=(
                    "A timeout or browser error occurred after Submit. Outcome unknown; "
                    "automatic duplicate submission is blocked."
                ),
                retry_allowed=False,
            )
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.FAILED.value,
            errors=[exc.message],
            message=f"Submission could not proceed before submitting: {exc.message}",
            retry_allowed=True,
        )
    except Exception as exc:
        exc_label = type(exc).__name__
        if clicked_submit:
            logger.warning(
                "[autofill.submission] Post-submit crash/timeout on %s: %s",
                session.id,
                exc_label,
            )
            return SubmissionExecutionOutcome(
                verification_status=SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value,
                submitted_verified=False,
                session_status=AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
                errors=[f"Post-submit interruption ({exc_label})."],
                message=(
                    "Browser interrupted or timed out after clicking Submit. Treating outcome as "
                    "submission_unknown to prevent duplicate external applications."
                ),
                retry_allowed=False,
            )
        return SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.FAILED.value,
            errors=[f"Submission error before Submit ({exc_label})."],
            message=f"Submission failed before submitting to ATS ({exc_label}).",
            retry_allowed=True,
        )
