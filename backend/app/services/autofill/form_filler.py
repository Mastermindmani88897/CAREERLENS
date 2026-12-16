"""
Automated Application Form Filling Engine for Phase 27.4.

Populates detected Greenhouse and Lever form fields using verified candidate
payload data and authorized resume storage files inside an isolated Playwright
browser session.

Strict Safety Guarantees:
- NEVER clicks Submit, Apply, Send Application, or triggers form submission.
- NEVER invents missing candidate data or screening answers.
- NEVER populates uncertain mappings automatically.
- NEVER overwrites existing user-entered field values without explicit authorization.
- Resolves resume attachments strictly from RESUME_UPLOAD_DIR after validation.
- Verifies populated field state post-interaction and records structured per-field telemetry.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger
from app.models.candidate import Resume
from app.services.autofill.field_mapper import FieldMappingItem
from app.services.autofill.form_detector import DetectedFormField
from app.services.resume_parser.exceptions import ResumeValidationError
from app.services.resume_parser.validator import validate_file_signature, validate_file_size

logger = get_logger("autofill.form_filler")

_SUPPORTED_RESUME_EXTENSIONS = frozenset({".pdf", ".doc", ".docx"})
_SUBMIT_CONTROL_KEYWORDS = ("submit", "apply now", "send application", "submit application")


class FieldExecutionStatus(StrEnum):
    """Per-field execution outcome status for Phase 27.4."""

    FILLED = "filled"
    VERIFIED = "verified"
    SKIPPED_MISSING_VALUE = "skipped_missing_value"
    SKIPPED_UNCERTAIN_MAPPING = "skipped_uncertain_mapping"
    SKIPPED_EXISTING_VALUE = "skipped_existing_value"
    SKIPPED_UNSUPPORTED = "skipped_unsupported"
    FAILED = "failed"


@dataclass(frozen=True)
class AuthorizedResumeResolution:
    """Validated resume file handle ready for Playwright upload without exposing internal paths."""

    resume_id: str
    filename: str
    file_type: str
    resolved_path: Path


@dataclass
class FieldExecutionResult:
    """Execution telemetry for a single detected ATS form field."""

    field_key: str
    label: str
    field_type: str
    mapping_source: str | None
    status: str
    reason: str | None = None
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_key": self.field_key,
            "label": self.label,
            "field_type": self.field_type,
            "mapping_source": self.mapping_source,
            "status": self.status,
            "reason": self.reason,
            "verified": self.verified,
        }


@dataclass
class ResumeAttachmentResult:
    """Safe resume upload outcome summary (never exposes internal storage paths)."""

    # attached_verified | attached | skipped_missing | skipped_unsupported | failed | not_applicable
    status: str
    resume_id: str | None = None
    filename: str | None = None
    file_type: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "resume_id": self.resume_id,
            "filename": self.filename,
            "file_type": self.file_type,
            "reason": self.reason,
        }


@dataclass
class FormFillExecutionResult:
    """Aggregate execution outcome across an entire ATS application form."""

    total_detected_fields: int = 0
    filled_count: int = 0
    verified_count: int = 0
    skipped_count: int = 0
    failed_count: int = 0
    resume_attachment: ResumeAttachmentResult = field(
        default_factory=lambda: ResumeAttachmentResult(status="not_applicable")
    )
    field_results: list[FieldExecutionResult] = field(default_factory=list)
    submitted: bool = False

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "total_detected_fields": self.total_detected_fields,
            "filled_count": self.filled_count,
            "verified_count": self.verified_count,
            "skipped_count": self.skipped_count,
            "failed_count": self.failed_count,
            "resume_attachment_status": self.resume_attachment.status,
            "submitted": False,
        }


def _parse_accept_extensions(accept: str | None) -> set[str]:
    """Parse HTML file input accept attribute into lowercase dot-extensions."""
    if not accept:
        return set()
    exts: set[str] = set()
    for token in accept.split(","):
        tok = token.strip().lower()
        if tok.startswith("."):
            exts.add(tok)
        elif tok == "application/pdf":
            exts.add(".pdf")
        elif tok in (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/msword",
        ):
            exts.update({".doc", ".docx"})
    return exts


def resolve_authorized_resume_file(
    resume: Resume | None,
    *,
    expected_profile_id: Any,
    accept: str | None = None,
    upload_dir: str | Path | None = None,
) -> tuple[AuthorizedResumeResolution | None, str | None, str | None]:
    """
    Validate and resolve an authorized resume document from RESUME_UPLOAD_DIR.

    Never accepts arbitrary paths from browser DOM or user requests, and never
    returns internal filesystem paths in error messages.

    Returns:
        (resolution, failure_status, safe_reason)
    """
    if resume is None:
        return (
            None,
            FieldExecutionStatus.SKIPPED_MISSING_VALUE.value,
            "No active resume is attached to this autofill session.",
        )

    if str(resume.candidate_profile_id) != str(expected_profile_id):
        return (
            None,
            FieldExecutionStatus.FAILED.value,
            "Resume ownership verification failed.",
        )

    if not resume.is_active:
        return (
            None,
            FieldExecutionStatus.SKIPPED_MISSING_VALUE.value,
            "Selected resume is inactive.",
        )

    raw_path = (resume.file_path or "").strip()
    if not raw_path:
        return (
            None,
            FieldExecutionStatus.FAILED.value,
            "Stored resume record has no associated storage reference.",
        )

    base_dir = Path(upload_dir or settings.RESUME_UPLOAD_DIR).resolve()
    try:
        resolved = Path(raw_path).resolve()
        resolved.relative_to(base_dir)
    except Exception:
        logger.warning(
            "[autofill.resume] Rejected resume path outside storage boundary for resume_id=%s",
            resume.id,
        )
        return (
            None,
            FieldExecutionStatus.FAILED.value,
            "Resume storage location failed security boundary verification.",
        )

    if not resolved.is_file():
        return (
            None,
            FieldExecutionStatus.FAILED.value,
            "Stored resume file could not be found in application storage.",
        )

    _, ext = os.path.splitext(resolved.name)
    ext = ext.lower()
    if ext not in _SUPPORTED_RESUME_EXTENSIONS:
        return (
            None,
            FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            (
                f"Resume format '{ext or resume.file_type}' is not supported "
                "for ATS upload (PDF/DOC/DOCX required)."
            ),
        )

    accepted_exts = _parse_accept_extensions(accept)
    if accepted_exts and ext not in accepted_exts:
        return (
            None,
            FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            f"Resume format '{ext}' does not match accepted types ({accept}).",
        )

    try:
        content = resolved.read_bytes()
        validate_file_size(content)
        if ext in (".pdf", ".docx"):
            validate_file_signature(content, ext)
        elif ext == ".doc" and not content.startswith(b"\xd0\xcf\x11\xe0"):
            raise ResumeValidationError("Invalid DOC file signature.")
    except ResumeValidationError as exc:
        return None, FieldExecutionStatus.FAILED.value, exc.safe_message
    except Exception:
        return (
            None,
            FieldExecutionStatus.FAILED.value,
            "Failed to read or verify stored resume document.",
        )

    return (
        AuthorizedResumeResolution(
            resume_id=str(resume.id),
            filename=resume.filename,
            file_type=resume.file_type,
            resolved_path=resolved,
        ),
        None,
        None,
    )


def _is_submit_control(field: DetectedFormField) -> bool:
    """Defensive guard ensuring submit/apply controls are never targeted."""
    if field.field_type in ("submit", "button", "reset", "image"):
        return True
    combined = f"{field.label} {field.accessible_name} {field.name_attr or ''}".lower()
    return any(kw in combined for kw in _SUBMIT_CONTROL_KEYWORDS)


async def resolve_field_locator(page: Any, field: DetectedFormField) -> Any | None:
    """
    Locate a form control on the Playwright page using Phase 27.3 stable locator
    strategies (id, name, label, role) and fallback selectors, avoiding fragile paths.
    """
    candidates: list[Any] = []

    if field.id_attr:
        candidates.append(page.locator(f"#{field.id_attr}"))
    if field.name_attr:
        candidates.append(page.locator(f'[name="{field.name_attr}"]'))

    strat = field.locator_strategy
    if strat is not None:
        if strat.strategy == "label" and strat.value:
            candidates.append(page.get_by_label(strat.value, exact=True))
        elif strat.strategy == "name" and strat.value:
            candidates.append(page.locator(f'[name="{strat.value}"]'))
        elif strat.strategy == "id" and strat.value:
            candidates.append(page.locator(f"#{strat.value}"))
        for sel in strat.fallback_selectors:
            candidates.append(page.locator(sel))

    if field.label:
        candidates.append(page.get_by_label(field.label, exact=False))

    for loc in candidates:
        if loc is None:
            continue
        try:
            count = await loc.count()
            if count == 1:
                return loc.first
            if count > 1 and field.field_type != "radio":
                # Prefer unique attribute selector before falling back to first match
                continue
        except Exception:
            continue

    # Final fallback for duplicate-labeled controls when attribute selectors failed
    for loc in candidates:
        if loc is None:
            continue
        try:
            if await loc.count() >= 1:
                return loc.first
        except Exception:
            continue

    return None


async def _is_disabled_or_readonly(locator: Any) -> bool:
    try:
        if await locator.is_disabled():
            return True
    except Exception:
        pass
    try:
        readonly = await locator.get_attribute("readonly")
        if readonly is not None:
            return True
    except Exception:
        pass
    return False


def _find_matching_option(
    field: DetectedFormField, desired_value: str
) -> tuple[str | None, str | None]:
    """Return exact (option_value, option_label) matching desired_value, or (None, None)."""
    target = desired_value.strip().lower()
    for opt in field.options:
        if opt.value.strip().lower() == target or opt.label.strip().lower() == target:
            return opt.value, opt.label
    return None, None


async def _fill_text_like_field(
    locator: Any,
    field: DetectedFormField,
    value_str: str,
    *,
    overwrite_existing: bool = False,
) -> FieldExecutionResult:
    if await _is_disabled_or_readonly(locator):
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            reason="Field is disabled or read-only.",
        )

    if not overwrite_existing:
        try:
            existing = (await locator.input_value() or "").strip()
            if existing:
                return FieldExecutionResult(
                    field_key=field.field_key,
                    label=field.label,
                    field_type=field.field_type,
                    mapping_source=None,
                    status=FieldExecutionStatus.SKIPPED_EXISTING_VALUE.value,
                    reason="Preserved existing user-entered value without overwriting.",
                )
        except Exception:
            pass

    await locator.fill(value_str)

    try:
        actual = (await locator.input_value() or "").strip()
        if actual == value_str.strip():
            return FieldExecutionResult(
                field_key=field.field_key,
                label=field.label,
                field_type=field.field_type,
                mapping_source=None,
                status=FieldExecutionStatus.VERIFIED.value,
                verified=True,
            )
    except Exception:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.FILLED.value,
            reason="Field populated; readback verification was unavailable.",
            verified=False,
        )

    return FieldExecutionResult(
        field_key=field.field_key,
        label=field.label,
        field_type=field.field_type,
        mapping_source=None,
        status=FieldExecutionStatus.FAILED.value,
        reason="Post-fill verification detected value mismatch.",
        verified=False,
    )


async def _fill_select_field(
    locator: Any,
    field: DetectedFormField,
    value_str: str,
    *,
    overwrite_existing: bool = False,
) -> FieldExecutionResult:
    if await _is_disabled_or_readonly(locator):
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            reason="Select field is disabled or read-only.",
        )

    if not overwrite_existing:
        try:
            current_val = (await locator.input_value() or "").strip()
            if current_val:
                return FieldExecutionResult(
                    field_key=field.field_key,
                    label=field.label,
                    field_type=field.field_type,
                    mapping_source=None,
                    status=FieldExecutionStatus.SKIPPED_EXISTING_VALUE.value,
                    reason="Preserved existing selected dropdown option.",
                )
        except Exception:
            pass

    opt_value, opt_label = _find_matching_option(field, value_str)
    if opt_value is None and opt_label is None:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNCERTAIN_MAPPING.value,
            reason="Mapped value does not match an exact option in dropdown.",
        )

    if opt_value:
        await locator.select_option(value=opt_value)
    else:
        await locator.select_option(label=opt_label)

    try:
        actual = (await locator.input_value() or "").strip()
        if (opt_value and actual == opt_value) or (not opt_value and actual):
            return FieldExecutionResult(
                field_key=field.field_key,
                label=field.label,
                field_type=field.field_type,
                mapping_source=None,
                status=FieldExecutionStatus.VERIFIED.value,
                verified=True,
            )
    except Exception:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.FILLED.value,
            verified=False,
        )

    return FieldExecutionResult(
        field_key=field.field_key,
        label=field.label,
        field_type=field.field_type,
        mapping_source=None,
        status=FieldExecutionStatus.FAILED.value,
        reason="Selected dropdown option could not be verified.",
        verified=False,
    )


async def _fill_radio_group(
    page: Any,
    field: DetectedFormField,
    value_str: str,
    *,
    overwrite_existing: bool = False,
) -> FieldExecutionResult:
    opt_value, opt_label = _find_matching_option(field, value_str)
    if opt_value is None and opt_label is None:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNCERTAIN_MAPPING.value,
            reason="Mapped value does not match an exact radio group option.",
        )

    if not overwrite_existing and field.name_attr:
        try:
            checked_count = await page.locator(
                f'input[type="radio"][name="{field.name_attr}"]:checked'
            ).count()
            if checked_count > 0:
                return FieldExecutionResult(
                    field_key=field.field_key,
                    label=field.label,
                    field_type=field.field_type,
                    mapping_source=None,
                    status=FieldExecutionStatus.SKIPPED_EXISTING_VALUE.value,
                    reason="Preserved existing radio group selection.",
                )
        except Exception:
            pass

    target_locator = None
    if field.name_attr and opt_value is not None:
        target_locator = page.locator(
            f'input[type="radio"][name="{field.name_attr}"][value="{opt_value}"]'
        ).first
    elif opt_label:
        target_locator = page.get_by_label(opt_label, exact=True).first

    if target_locator is None or await target_locator.count() == 0:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.FAILED.value,
            reason="Matching radio option control not found on page.",
        )

    if await _is_disabled_or_readonly(target_locator):
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            reason="Radio option is disabled.",
        )

    await target_locator.check()
    try:
        if await target_locator.is_checked():
            return FieldExecutionResult(
                field_key=field.field_key,
                label=field.label,
                field_type=field.field_type,
                mapping_source=None,
                status=FieldExecutionStatus.VERIFIED.value,
                verified=True,
            )
    except Exception:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.FILLED.value,
            verified=False,
        )

    return FieldExecutionResult(
        field_key=field.field_key,
        label=field.label,
        field_type=field.field_type,
        mapping_source=None,
        status=FieldExecutionStatus.FAILED.value,
        reason="Radio selection could not be verified.",
    )


async def _fill_checkbox_field(
    locator: Any,
    field: DetectedFormField,
    value: Any,
    *,
    overwrite_existing: bool = False,
) -> FieldExecutionResult:
    if not isinstance(value, bool):
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNCERTAIN_MAPPING.value,
            reason="Checkbox requires explicit boolean candidate decision.",
        )

    if await _is_disabled_or_readonly(locator):
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
            reason="Checkbox is disabled.",
        )

    try:
        currently_checked = await locator.is_checked()
        if currently_checked and not overwrite_existing and not value:
            return FieldExecutionResult(
                field_key=field.field_key,
                label=field.label,
                field_type=field.field_type,
                mapping_source=None,
                status=FieldExecutionStatus.SKIPPED_EXISTING_VALUE.value,
                reason="Preserved existing checked state.",
            )
    except Exception:
        pass

    await locator.set_checked(value)
    try:
        if await locator.is_checked() == value:
            return FieldExecutionResult(
                field_key=field.field_key,
                label=field.label,
                field_type=field.field_type,
                mapping_source=None,
                status=FieldExecutionStatus.VERIFIED.value,
                verified=True,
            )
    except Exception:
        return FieldExecutionResult(
            field_key=field.field_key,
            label=field.label,
            field_type=field.field_type,
            mapping_source=None,
            status=FieldExecutionStatus.FILLED.value,
            verified=False,
        )

    return FieldExecutionResult(
        field_key=field.field_key,
        label=field.label,
        field_type=field.field_type,
        mapping_source=None,
        status=FieldExecutionStatus.FAILED.value,
        reason="Checkbox state could not be verified.",
    )


async def execute_form_fill(
    page: Any,
    *,
    detected_fields: list[DetectedFormField],
    field_mappings: list[FieldMappingItem],
    resume: Resume | None,
    candidate_profile_id: Any,
    overwrite_existing: bool = False,
    upload_dir: str | Path | None = None,
) -> FormFillExecutionResult:
    """
    Populate verified candidate data into detected ATS form fields on a live Playwright page.

    Strictly skips missing values, uncertain mappings, existing values, disabled/unsupported
    controls, and never clicks any submit/apply control.
    """
    mapping_by_key = {m.field_key: m for m in field_mappings}
    results: list[FieldExecutionResult] = []
    resume_attachment = ResumeAttachmentResult(status="not_applicable")

    field_timeout_ms = min(5000, max(1000, settings.AUTOFILL_NAVIGATION_TIMEOUT_MS // 4))

    for field_obj in detected_fields:
        if _is_submit_control(field_obj):
            results.append(
                FieldExecutionResult(
                    field_key=field_obj.field_key,
                    label=field_obj.label,
                    field_type=field_obj.field_type,
                    mapping_source=None,
                    status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
                    reason="Submission controls are strictly prohibited in Phase 27.4.",
                )
            )
            continue

        mapping = mapping_by_key.get(field_obj.field_key)
        if mapping is None:
            results.append(
                FieldExecutionResult(
                    field_key=field_obj.field_key,
                    label=field_obj.label,
                    field_type=field_obj.field_type,
                    mapping_source=None,
                    status=FieldExecutionStatus.SKIPPED_MISSING_VALUE.value,
                    reason="No mapping record available for detected field.",
                )
            )
            continue

        # 1. File upload (Resume attachment)
        if field_obj.field_type == "file":
            if mapping.candidate_source != "resume.attachment":
                results.append(
                    FieldExecutionResult(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        mapping_source=mapping.candidate_source,
                        status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
                        reason=mapping.reason or "File upload field is not a resume attachment.",
                    )
                )
                continue

            resolution, err_status, err_reason = resolve_authorized_resume_file(
                resume,
                expected_profile_id=candidate_profile_id,
                accept=field_obj.accept,
                upload_dir=upload_dir,
            )
            if resolution is None:
                att_status = (
                    "skipped_missing"
                    if err_status == FieldExecutionStatus.SKIPPED_MISSING_VALUE.value
                    else (
                        "skipped_unsupported"
                        if err_status == FieldExecutionStatus.SKIPPED_UNSUPPORTED.value
                        else "failed"
                    )
                )
                resume_attachment = ResumeAttachmentResult(
                    status=att_status,
                    resume_id=str(resume.id) if resume else None,
                    filename=resume.filename if resume else None,
                    file_type=resume.file_type if resume else None,
                    reason=err_reason,
                )
                results.append(
                    FieldExecutionResult(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        mapping_source="resume.attachment",
                        status=err_status or FieldExecutionStatus.FAILED.value,
                        reason=err_reason,
                    )
                )
                continue

            try:
                locator = await resolve_field_locator(page, field_obj)
                if locator is None:
                    raise RuntimeError("Resume upload input element could not be located.")
                if await _is_disabled_or_readonly(locator):
                    resume_attachment = ResumeAttachmentResult(
                        status="skipped_unsupported",
                        resume_id=resolution.resume_id,
                        filename=resolution.filename,
                        file_type=resolution.file_type,
                        reason="Resume upload input is disabled.",
                    )
                    results.append(
                        FieldExecutionResult(
                            field_key=field_obj.field_key,
                            label=field_obj.label,
                            field_type=field_obj.field_type,
                            mapping_source="resume.attachment",
                            status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
                            reason="Resume upload input is disabled.",
                        )
                    )
                    continue

                await locator.set_input_files(str(resolution.resolved_path))
                attached_name = ""
                try:
                    attached_name = str(
                        await locator.evaluate(
                            "(el) => (el.files && el.files.length > 0 ? el.files[0].name : '')"
                        )
                        or ""
                    )
                except Exception:
                    attached_name = ""

                if attached_name:
                    resume_attachment = ResumeAttachmentResult(
                        status="attached_verified",
                        resume_id=resolution.resume_id,
                        filename=resolution.filename,
                        file_type=resolution.file_type,
                    )
                    results.append(
                        FieldExecutionResult(
                            field_key=field_obj.field_key,
                            label=field_obj.label,
                            field_type=field_obj.field_type,
                            mapping_source="resume.attachment",
                            status=FieldExecutionStatus.VERIFIED.value,
                            verified=True,
                        )
                    )
                else:
                    resume_attachment = ResumeAttachmentResult(
                        status="attached",
                        resume_id=resolution.resume_id,
                        filename=resolution.filename,
                        file_type=resolution.file_type,
                        reason="File assigned; browser file-list readback was unavailable.",
                    )
                    results.append(
                        FieldExecutionResult(
                            field_key=field_obj.field_key,
                            label=field_obj.label,
                            field_type=field_obj.field_type,
                            mapping_source="resume.attachment",
                            status=FieldExecutionStatus.FILLED.value,
                            reason="File assigned; browser verification unavailable.",
                            verified=False,
                        )
                    )
            except Exception as exc:
                reason = f"Failed to attach resume ({type(exc).__name__})."
                resume_attachment = ResumeAttachmentResult(
                    status="failed",
                    resume_id=resolution.resume_id,
                    filename=resolution.filename,
                    file_type=resolution.file_type,
                    reason=reason,
                )
                results.append(
                    FieldExecutionResult(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        mapping_source="resume.attachment",
                        status=FieldExecutionStatus.FAILED.value,
                        reason=reason,
                    )
                )
            continue

        # 2. Skip uncertain, unmapped, or missing mappings strictly
        if mapping.mapping_status == "uncertain" or mapping.requires_review:
            results.append(
                FieldExecutionResult(
                    field_key=field_obj.field_key,
                    label=field_obj.label,
                    field_type=field_obj.field_type,
                    mapping_source=mapping.candidate_source,
                    status=FieldExecutionStatus.SKIPPED_UNCERTAIN_MAPPING.value,
                    reason=mapping.reason
                    or "Mapping marked uncertain and requires candidate review.",
                )
            )
            continue

        if (
            mapping.mapping_status in ("missing", "unmapped")
            or mapping.mapped_value is None
            or mapping.mapped_value == ""
        ):
            results.append(
                FieldExecutionResult(
                    field_key=field_obj.field_key,
                    label=field_obj.label,
                    field_type=field_obj.field_type,
                    mapping_source=mapping.candidate_source,
                    status=FieldExecutionStatus.SKIPPED_MISSING_VALUE.value,
                    reason=mapping.reason or "No verified candidate value available.",
                )
            )
            continue

        # 3. Populate standard controls with bounded waits and per-field fault isolation
        try:
            if field_obj.field_type == "radio":
                res = await _fill_radio_group(
                    page,
                    field_obj,
                    str(mapping.mapped_value),
                    overwrite_existing=overwrite_existing,
                )
            else:
                locator = await resolve_field_locator(page, field_obj)
                if locator is None:
                    results.append(
                        FieldExecutionResult(
                            field_key=field_obj.field_key,
                            label=field_obj.label,
                            field_type=field_obj.field_type,
                            mapping_source=mapping.candidate_source,
                            status=FieldExecutionStatus.FAILED.value,
                            reason="Target field disappeared or could not be located on page.",
                        )
                    )
                    continue

                # Bounded wait for dynamically rendered fields
                try:
                    await locator.wait_for(state="visible", timeout=field_timeout_ms)
                except Exception:
                    pass

                if field_obj.field_type in (
                    "text",
                    "email",
                    "tel",
                    "url",
                    "number",
                    "date",
                    "textarea",
                ):
                    res = await _fill_text_like_field(
                        locator,
                        field_obj,
                        str(mapping.mapped_value),
                        overwrite_existing=overwrite_existing,
                    )
                elif field_obj.field_type == "select":
                    res = await _fill_select_field(
                        locator,
                        field_obj,
                        str(mapping.mapped_value),
                        overwrite_existing=overwrite_existing,
                    )
                elif field_obj.field_type == "checkbox":
                    res = await _fill_checkbox_field(
                        locator,
                        field_obj,
                        mapping.mapped_value,
                        overwrite_existing=overwrite_existing,
                    )
                else:
                    res = FieldExecutionResult(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        mapping_source=mapping.candidate_source,
                        status=FieldExecutionStatus.SKIPPED_UNSUPPORTED.value,
                        reason=f"Unsupported field type '{field_obj.field_type}'.",
                    )

            res.mapping_source = mapping.candidate_source
            results.append(res)
        except Exception as exc:
            results.append(
                FieldExecutionResult(
                    field_key=field_obj.field_key,
                    label=field_obj.label,
                    field_type=field_obj.field_type,
                    mapping_source=mapping.candidate_source,
                    status=FieldExecutionStatus.FAILED.value,
                    reason=f"Field interaction failed ({type(exc).__name__}).",
                )
            )

    filled_count = sum(
        1
        for r in results
        if r.status in (FieldExecutionStatus.FILLED.value, FieldExecutionStatus.VERIFIED.value)
    )
    verified_count = sum(1 for r in results if r.status == FieldExecutionStatus.VERIFIED.value)
    skipped_count = sum(1 for r in results if r.status.startswith("skipped_"))
    failed_count = sum(1 for r in results if r.status == FieldExecutionStatus.FAILED.value)

    return FormFillExecutionResult(
        total_detected_fields=len(detected_fields),
        filled_count=filled_count,
        verified_count=verified_count,
        skipped_count=skipped_count,
        failed_count=failed_count,
        resume_attachment=resume_attachment,
        field_results=results,
        submitted=False,
    )
