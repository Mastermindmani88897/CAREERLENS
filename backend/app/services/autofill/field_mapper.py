"""
Candidate-to-Form Field Mapper for Phase 27.3.

Maps DetectedFormField instances against the candidate's verified normalized payload:
- Supports full name, first/last name, email, phone, location, education,
  college/university, degree, graduation year, skills, work experience,
  projects, LinkedIn, GitHub, portfolio URLs, and resume upload fields.
- Never fabricates missing data.
- Marks ambiguous, multi-record, or fuzzy-select mappings as uncertain for user review.
- Identifies required fields with missing values.
- Preserves distinct mappings when multiple fields share similar labels.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.services.autofill.form_detector import DetectedFormField

_SCREENING_KEYWORDS = (
    "authorized",
    "authorization",
    "sponsorship",
    "visa",
    "salary",
    "compensation",
    "gender",
    "race",
    "ethnicity",
    "veteran",
    "disability",
    "pronoun",
    "demographic",
    "relocat",
    "start date",
    "notice period",
    "serving notice",
    "last working day",
    "payroll",
    "cover letter",
    "why do you want",
    "why are you interested",
    "how did you hear",
)


@dataclass
class FieldMappingItem:
    """Mapping evaluation for a single detected ATS form field."""

    field_key: str
    label: str
    field_type: str
    required: bool
    candidate_source: str | None = None
    mapped_value: Any = None
    confidence: str = "none"  # "high" | "medium" | "low" | "none"
    mapping_status: str = "unmapped"  # "mapped" | "uncertain" | "missing" | "unmapped"
    requires_review: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_key": self.field_key,
            "label": self.label,
            "field_type": self.field_type,
            "required": self.required,
            "candidate_source": self.candidate_source,
            "mapped_value": self.mapped_value,
            "confidence": self.confidence,
            "mapping_status": self.mapping_status,
            "requires_review": self.requires_review,
            "reason": self.reason,
        }


@dataclass
class MissingFieldItem:
    """Missing required form field requiring candidate input prior to filling."""

    field_key: str
    label: str
    field_type: str
    candidate_source: str | None = None
    reason: str = "Required field has no verified candidate value."

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_key": self.field_key,
            "label": self.label,
            "field_type": self.field_type,
            "candidate_source": self.candidate_source,
            "reason": self.reason,
        }


@dataclass
class FieldMappingResult:
    """Complete mapping & preview summary across all detected form fields."""

    mappings: list[FieldMappingItem] = field(default_factory=list)
    missing_required_fields: list[MissingFieldItem] = field(default_factory=list)
    uncertain_mappings: list[FieldMappingItem] = field(default_factory=list)
    total_detected_fields: int = 0
    mapped_count: int = 0
    uncertain_count: int = 0
    missing_required_count: int = 0
    unmapped_count: int = 0
    ready_for_review: bool = False


def _searchable_text(field_obj: DetectedFormField) -> str:
    parts = [
        field_obj.label,
        field_obj.accessible_name,
        field_obj.name_attr or "",
        field_obj.id_attr or "",
        field_obj.autocomplete or "",
        field_obj.placeholder or "",
        field_obj.description or "",
    ]
    return " ".join(p.lower() for p in parts if p).strip()


def _match_select_option(
    field_obj: DetectedFormField,
    candidate_value: str,
) -> tuple[str | None, bool]:
    """
    Attempt to match a candidate string against <select>/<radio> options.
    Returns (matched_value_or_preview, is_exact_match).
    """
    if not field_obj.options or not candidate_value:
        return None, False

    target = candidate_value.strip().lower()
    for opt in field_obj.options:
        if opt.label.strip().lower() == target or opt.value.strip().lower() == target:
            return opt.label or opt.value, True

    # Fuzzy containment match (marks uncertain for review)
    for opt in field_obj.options:
        opt_l = opt.label.strip().lower()
        if opt_l and (target in opt_l or opt_l in target):
            return opt.label or opt.value, False

    return None, False


def _format_experience_summary(experiences: list[dict[str, Any]]) -> str:
    if not experiences:
        return ""
    lines: list[str] = []
    for exp in experiences[:3]:
        title = (exp.get("title") or "").strip()
        company = (exp.get("company") or "").strip()
        start = exp.get("start_date") or ""
        end = "Present" if exp.get("is_current") else (exp.get("end_date") or "")
        span = f" ({start} - {end})" if start or end else ""
        header = " at ".join(p for p in (title, company) if p)
        if header:
            lines.append(f"{header}{span}")
    return "; ".join(lines)


def _format_projects_summary(projects: list[dict[str, Any]]) -> str:
    if not projects:
        return ""
    lines: list[str] = []
    for proj in projects[:3]:
        title = (proj.get("title") or "").strip()
        url = (proj.get("project_url") or proj.get("repo_url") or "").strip()
        if title and url:
            lines.append(f"{title} ({url})")
        elif title:
            lines.append(title)
    return "; ".join(lines)


def _resolve_candidate_rule(
    field_obj: DetectedFormField,
    payload: dict[str, Any],
) -> tuple[str | None, Any, str, bool, str | None]:
    """
    Determine the candidate source, value, confidence, uncertainty flag, and reason
    for a single form field without inventing any data.

    Returns:
        (candidate_source, value, confidence, is_uncertain, reason)
    """
    contact: dict[str, Any] = payload.get("contact") or {}
    educations: list[dict[str, Any]] = payload.get("educations") or []
    experiences: list[dict[str, Any]] = payload.get("experiences") or []
    projects: list[dict[str, Any]] = payload.get("projects") or []
    skills: list[str] = payload.get("skills") or []
    resume: dict[str, Any] | None = payload.get("resume")

    text = _searchable_text(field_obj)
    ac = (field_obj.autocomplete or "").lower().strip()
    primary_edu = educations[0] if educations else {}
    primary_exp = experiences[0] if experiences else {}

    # 1. File upload fields (Resume vs Cover Letter)
    if field_obj.field_type == "file":
        if "cover" in text:
            return None, None, "none", False, "Cover letter upload requires candidate file."
        if "resume" in text or "cv" in text or "attach" in text:
            if resume:
                return (
                    "resume.attachment",
                    {
                        "resume_id": resume.get("resume_id"),
                        "filename": resume.get("filename"),
                        "file_type": resume.get("file_type"),
                    },
                    "high",
                    False,
                    None,
                )
            return "resume.attachment", None, "high", False, "No active resume attached."
        return None, None, "none", True, "File upload purpose is ambiguous."

    # 2. Screening / demographic / custom employer questions — NEVER invent
    if any(kw in text for kw in _SCREENING_KEYWORDS):
        return (
            None,
            None,
            "none",
            False,
            "Employer screening or disclosure question requires explicit candidate answer.",
        )

    # 3. Name fields
    if ac == "given-name" or re.search(r"\b(first[\s_\-]*name|fname)\b", text):
        return "contact.first_name", contact.get("first_name") or None, "high", False, None

    if ac == "family-name" or re.search(r"\b(last[\s_\-]*name|lname|surname)\b", text):
        return "contact.last_name", contact.get("last_name") or None, "high", False, None

    if ac == "name" or re.search(
        r"\b(full[\s_\-]*name|your[\s_\-]*name|candidate[\s_\-]*name)\b", text
    ):
        return "contact.full_name", contact.get("full_name") or None, "high", False, None

    # Lever uses name="name" with label "Full name"
    if (field_obj.name_attr or "").lower() == "name" and "company" not in text:
        return "contact.full_name", contact.get("full_name") or None, "high", False, None

    # 4. Contact fields
    if field_obj.field_type == "email" or ac == "email" or re.search(r"\be[\-_]?mail\b", text):
        return "contact.email", contact.get("email") or None, "high", False, None

    if (
        field_obj.field_type == "tel"
        or ac == "tel"
        or re.search(r"\b(phone|mobile|telephone)\b", text)
    ):
        return "contact.phone", contact.get("phone") or None, "high", False, None

    # 5. Profile / social links
    if "linkedin" in text:
        return "contact.linkedin_url", contact.get("linkedin_url") or None, "high", False, None

    if "github" in text:
        return "contact.github_url", contact.get("github_url") or None, "high", False, None

    if "portfolio" in text or "personal website" in text or "personal site" in text:
        return "contact.portfolio_url", contact.get("portfolio_url") or None, "high", False, None

    if re.search(r"\b(website|other url|urls?)\b", text):
        val = contact.get("portfolio_url") or contact.get("github_url") or None
        src = "contact.portfolio_url" if contact.get("portfolio_url") else "contact.github_url"
        if val:
            return (
                src,
                val,
                "medium",
                True,
                "Generic website/URL field; verify preferred link (portfolio vs GitHub).",
            )
        return "contact.portfolio_url", None, "medium", False, None

    # 6. Location
    if re.search(r"\b(location|city|where are you based|current address)\b", text):
        loc = contact.get("location_full") or contact.get("location_city") or None
        is_multi_part = "city" in text and not contact.get("location_city")
        return (
            "contact.location",
            loc if not is_multi_part else None,
            "high" if contact.get("location_city") else "medium",
            False if contact.get("location_city") else bool(loc),
            None,
        )

    # 7. Education fields
    if re.search(r"\b(university|college|school|institution)\b", text):
        inst = primary_edu.get("institution") or None
        multi = len(educations) > 1
        return (
            "education.institution",
            inst,
            "medium" if multi else "high",
            multi,
            "Multiple education records found; using most recent entry." if multi else None,
        )

    if re.search(r"\b(degree|major|discipline|field of study|education level)\b", text):
        degree_text = (
            primary_edu.get("degree")
            or primary_edu.get("field_of_study")
            or primary_edu.get("education_level")
            or None
        )
        multi = len(educations) > 1
        return (
            "education.degree",
            degree_text,
            "medium" if multi else "high",
            multi,
            "Multiple education records found; verify selected degree." if multi else None,
        )

    if re.search(r"\b(graduation|grad[\s_\-]*year|year of completion)\b", text):
        grad_year = primary_edu.get("graduation_year")
        val = str(grad_year) if grad_year is not None else None
        return "education.graduation_year", val, "high", False, None

    # 8. Work experience & current company/title
    if re.search(r"\b(current company|current employer|org|organization)\b", text):
        company = primary_exp.get("company") or None
        return "experiences.company", company, "high", False, None

    if re.search(r"\b(current title|current role|job title)\b", text):
        title = primary_exp.get("title") or None
        return "experiences.title", title, "high", False, None

    if re.search(r"\b(work experience|employment history|experience summary)\b", text):
        summary = _format_experience_summary(experiences) or None
        return (
            "experiences",
            summary,
            "medium",
            bool(summary),
            "Summarized work history for free-text field; please review formatting.",
        )

    # 9. Skills & Projects
    if re.search(r"\b(skills|technologies|tech stack)\b", text):
        val = ", ".join(skills) if skills else None
        return "skills", val, "high", False, None

    if re.search(r"\b(projects?|project link|notable work)\b", text):
        summary = _format_projects_summary(projects) or None
        return (
            "projects",
            summary,
            "medium",
            bool(summary),
            "Formatted candidate projects summary; please review.",
        )

    # 10. Unrecognized / custom question
    return (
        None,
        None,
        "none",
        False,
        "Custom employer question without deterministic profile match.",
    )


def map_form_fields_to_candidate(
    detected_fields: list[DetectedFormField],
    normalized_payload: dict[str, Any],
) -> FieldMappingResult:
    """
    Map every detected ATS form field to verified candidate data in `normalized_payload`.
    """
    mappings: list[FieldMappingItem] = []
    missing_required: list[MissingFieldItem] = []
    uncertain: list[FieldMappingItem] = []

    mapped_count = 0
    uncertain_count = 0
    unmapped_count = 0

    for field_obj in detected_fields:
        source, value, confidence, is_uncertain, reason = _resolve_candidate_rule(
            field_obj, normalized_payload
        )

        # Validate select/radio options when a value is proposed
        if value is not None and field_obj.field_type in ("select", "radio") and field_obj.options:
            matched_opt, exact = _match_select_option(field_obj, str(value))
            if matched_opt is None:
                is_uncertain = True
                confidence = "low"
                reason = (
                    "Candidate value does not match available options cleanly; review required."
                )
            else:
                value = matched_opt
                if not exact:
                    is_uncertain = True
                    confidence = "medium"
                    reason = "Fuzzy match against dropdown/radio options; confirm selection."

        if source is None and value is None:
            status = "unmapped"
            unmapped_count += 1
            requires_review = field_obj.required
            item = FieldMappingItem(
                field_key=field_obj.field_key,
                label=field_obj.label,
                field_type=field_obj.field_type,
                required=field_obj.required,
                candidate_source=None,
                mapped_value=None,
                confidence="none",
                mapping_status=status,
                requires_review=requires_review,
                reason=reason,
            )
            mappings.append(item)
            if field_obj.required:
                missing_required.append(
                    MissingFieldItem(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        candidate_source=None,
                        reason=reason
                        or "Required custom employer question requires candidate input.",
                    )
                )
            continue

        if value is None or value == "":
            status = "missing"
            item = FieldMappingItem(
                field_key=field_obj.field_key,
                label=field_obj.label,
                field_type=field_obj.field_type,
                required=field_obj.required,
                candidate_source=source,
                mapped_value=None,
                confidence=confidence,
                mapping_status=status,
                requires_review=field_obj.required,
                reason=reason or f"Candidate profile is missing verified '{source}'.",
            )
            mappings.append(item)
            if field_obj.required:
                missing_required.append(
                    MissingFieldItem(
                        field_key=field_obj.field_key,
                        label=field_obj.label,
                        field_type=field_obj.field_type,
                        candidate_source=source,
                        reason=item.reason or "Required candidate field is missing.",
                    )
                )
            continue

        if is_uncertain:
            status = "uncertain"
            uncertain_count += 1
            item = FieldMappingItem(
                field_key=field_obj.field_key,
                label=field_obj.label,
                field_type=field_obj.field_type,
                required=field_obj.required,
                candidate_source=source,
                mapped_value=value,
                confidence=confidence,
                mapping_status=status,
                requires_review=True,
                reason=reason or "Mapping has ambiguity and requires candidate confirmation.",
            )
            mappings.append(item)
            uncertain.append(item)
            continue

        status = "mapped"
        mapped_count += 1
        item = FieldMappingItem(
            field_key=field_obj.field_key,
            label=field_obj.label,
            field_type=field_obj.field_type,
            required=field_obj.required,
            candidate_source=source,
            mapped_value=value,
            confidence=confidence,
            mapping_status=status,
            requires_review=False,
            reason=reason,
        )
        mappings.append(item)

    return FieldMappingResult(
        mappings=mappings,
        missing_required_fields=missing_required,
        uncertain_mappings=uncertain,
        total_detected_fields=len(detected_fields),
        mapped_count=mapped_count,
        uncertain_count=uncertain_count,
        missing_required_count=len(missing_required),
        unmapped_count=unmapped_count,
        ready_for_review=len(detected_fields) > 0,
    )
