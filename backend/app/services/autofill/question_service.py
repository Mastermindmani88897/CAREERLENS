"""
Missing Application Question Detection, Classification, Suggestion & Validation (Phase 27.5).

Identifies unanswered screening and application questions from inspected ATS forms,
classifies them into structured categories, generates verified-only answer suggestions
(never inventing sensitive/personal disclosures or missing data), and strictly validates
candidate-provided answers prior to saving reviewed drafts.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any

from app.services.autofill.exceptions import AnswerValidationError
from app.services.autofill.field_mapper import FieldMappingItem
from app.services.autofill.form_detector import DetectedFormField

_MAX_SHORT_TEXT_LEN = 1000
_MAX_LONG_TEXT_LEN = 5000


class QuestionType(StrEnum):
    """Supported application question input types."""

    TEXT = "text"
    LONG_ANSWER = "long_answer"
    YES_NO = "yes_no"
    SINGLE_CHOICE = "single_choice"
    MULTIPLE_CHOICE = "multiple_choice"
    NUMERIC = "numeric"
    DATE = "date"


class QuestionCategory(StrEnum):
    """Canonical classification categories for ATS application questions."""

    CANDIDATE_PROFILE_INFORMATION = "candidate_profile_information"
    EDUCATION = "education"
    WORK_EXPERIENCE = "work_experience"
    TECHNICAL_SKILLS = "technical_skills"
    BEHAVIORAL_QUESTIONS = "behavioral_questions"
    MOTIVATION_AND_COMPANY_INTEREST = "motivation_and_company_interest"
    SALARY_AND_COMPENSATION = "salary_and_compensation"
    AVAILABILITY_AND_NOTICE_PERIOD = "availability_and_notice_period"
    WORK_AUTHORIZATION = "work_authorization"
    RELOCATION = "relocation"
    OTHER_JOB_SPECIFIC_QUESTIONS = "other_job_specific_questions"


_NON_SUGGESTIBLE_CATEGORIES = frozenset(
    {
        QuestionCategory.WORK_AUTHORIZATION.value,
        QuestionCategory.RELOCATION.value,
        QuestionCategory.SALARY_AND_COMPENSATION.value,
        QuestionCategory.AVAILABILITY_AND_NOTICE_PERIOD.value,
        QuestionCategory.BEHAVIORAL_QUESTIONS.value,
        QuestionCategory.MOTIVATION_AND_COMPANY_INTEREST.value,
    }
)


@dataclass
class ApplicationQuestion:
    """Structured representation of a detected application question and its review state."""

    field_key: str
    question_text: str
    field_type: str
    question_type: str
    question_category: str
    required: bool = False
    description: str | None = None
    placeholder: str | None = None
    options: list[dict[str, str]] = field(default_factory=list)
    mapping_status: str = "unmapped"
    candidate_source: str | None = None
    suggested_answer: Any = None
    suggestion_source: str = "none"  # "candidate_profile" | "none"
    is_ai_generated: bool = False
    is_uncertain: bool = False
    suggestion_reason: str | None = None
    answer: Any = None
    answer_source: str = "none"  # "none" | "profile_suggested" | "candidate_provided"
    confirmed: bool = False
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_key": self.field_key,
            "question_text": self.question_text,
            "field_type": self.field_type,
            "question_type": self.question_type,
            "question_category": self.question_category,
            "required": self.required,
            "description": self.description,
            "placeholder": self.placeholder,
            "options": list(self.options),
            "mapping_status": self.mapping_status,
            "candidate_source": self.candidate_source,
            "suggested_answer": self.suggested_answer,
            "suggestion_source": self.suggestion_source,
            "is_ai_generated": self.is_ai_generated,
            "is_uncertain": self.is_uncertain,
            "suggestion_reason": self.suggestion_reason,
            "answer": self.answer,
            "answer_source": self.answer_source,
            "confirmed": self.confirmed,
            "updated_at": self.updated_at,
        }


def _searchable_question_text(field_obj: DetectedFormField) -> str:
    parts = [
        field_obj.label,
        field_obj.accessible_name,
        field_obj.description or "",
        field_obj.placeholder or "",
        field_obj.name_attr or "",
        field_obj.id_attr or "",
    ]
    return " ".join(p.lower() for p in parts if p).strip()


def classify_question_category(field_obj: DetectedFormField) -> str:
    """Deterministically classify a detected field/question into one of 11 categories."""
    text = _searchable_question_text(field_obj)

    if re.search(
        r"\b(authoriz\w*|sponsorship|visa|work permit|citizenship|"
        r"legally eligible to work|right to work)\b",
        text,
    ):
        return QuestionCategory.WORK_AUTHORIZATION.value

    if re.search(r"\b(relocat\w*|willing to move|commute|onsite|hybrid|in[\s\-]*person)\b", text):
        return QuestionCategory.RELOCATION.value

    if re.search(
        r"\b(salary|compensation|expected pay|pay expectation|hourly rate|desired pay|ctc|ote)\b",
        text,
    ):
        return QuestionCategory.SALARY_AND_COMPENSATION.value

    if re.search(
        r"\b(notice period|start date|available to start|earliest start|how soon|availability)\b",
        text,
    ):
        return QuestionCategory.AVAILABILITY_AND_NOTICE_PERIOD.value

    if re.search(
        r"\b(tell me about a time|describe a challenge|conflict|disagree|mistake|"
        r"leadership|difficult situation|teamwork|proud of)\b",
        text,
    ):
        return QuestionCategory.BEHAVIORAL_QUESTIONS.value

    if re.search(
        r"\b(why do you want|why are you interested|what excites you|why this role|"
        r"why our company|cover letter|motivation)\b",
        text,
    ):
        return QuestionCategory.MOTIVATION_AND_COMPANY_INTEREST.value

    if re.search(
        r"\b(university|college|school|institution|degree|major|gpa|cgpa|"
        r"graduation|grad year|field of study|education)\b",
        text,
    ):
        return QuestionCategory.EDUCATION.value

    if re.search(
        r"\b(years of experience|work experience|employment history|current company|"
        r"current employer|current title|previous role|how many years)\b",
        text,
    ):
        return QuestionCategory.WORK_EXPERIENCE.value

    if re.search(
        r"\b(skills|technologies|tech stack|programming|framework|proficient|"
        r"experience with|languages)\b",
        text,
    ):
        return QuestionCategory.TECHNICAL_SKILLS.value

    if re.search(
        r"\b(first[\s_\-]*name|last[\s_\-]*name|full[\s_\-]*name|email|phone|mobile|"
        r"location|city|address|linkedin|github|portfolio|website|url)\b",
        text,
    ):
        return QuestionCategory.CANDIDATE_PROFILE_INFORMATION.value

    return QuestionCategory.OTHER_JOB_SPECIFIC_QUESTIONS.value


def detect_question_type(field_obj: DetectedFormField) -> str:
    """Determine the semantic question type for input rendering and validation."""
    text = _searchable_question_text(field_obj)
    opts = field_obj.options or []
    opt_labels = {o.label.strip().lower() for o in opts if o.label.strip()}
    opt_values = {o.value.strip().lower() for o in opts if o.value.strip()}
    non_placeholder_opts = [
        o for o in opts if o.value.strip() != "" or o.label.strip().lower() != "select..."
    ]

    if field_obj.field_type == "date":
        return QuestionType.DATE.value

    if field_obj.field_type == "number":
        return QuestionType.NUMERIC.value

    if field_obj.field_type == "textarea":
        return QuestionType.LONG_ANSWER.value

    if field_obj.field_type == "checkbox":
        if len(non_placeholder_opts) > 1:
            return QuestionType.MULTIPLE_CHOICE.value
        return QuestionType.YES_NO.value

    if field_obj.field_type in ("radio", "select"):
        yes_no_tokens = {"yes", "no", "true", "false"}
        if len(non_placeholder_opts) == 2 and (
            (opt_labels <= yes_no_tokens and len(opt_labels) == 2)
            or (opt_values <= yes_no_tokens and len(opt_values) == 2)
        ):
            return QuestionType.YES_NO.value
        if len(non_placeholder_opts) > 0:
            return QuestionType.SINGLE_CHOICE.value

    if field_obj.field_type == "text":
        if re.search(r"\b(start date|available date|graduation date|date)\b", text):
            return QuestionType.DATE.value
        if re.search(
            r"\b(how many years|years of experience|expected salary|salary|notice.*days|"
            r"graduation year|gpa|cgpa)\b",
            text,
        ):
            return QuestionType.NUMERIC.value

    return QuestionType.TEXT.value


def _compute_verified_experience_years(experiences: list[dict[str, Any]]) -> float | None:
    """Compute total non-overlapping or bounded years directly from stored experience dates."""
    if not experiences:
        return None
    intervals: list[tuple[date, date]] = []
    today = datetime.now(UTC).date()
    for exp in experiences:
        raw_start = exp.get("start_date")
        if not raw_start:
            continue
        try:
            start_dt = date.fromisoformat(str(raw_start))
        except ValueError:
            continue
        if exp.get("is_current"):
            end_dt = today
        elif exp.get("end_date"):
            try:
                end_dt = date.fromisoformat(str(exp.get("end_date")))
            except ValueError:
                continue
        else:
            continue
        if end_dt >= start_dt:
            intervals.append((start_dt, end_dt))

    if not intervals:
        return None

    intervals.sort(key=lambda x: x[0])
    merged: list[tuple[date, date]] = [intervals[0]]
    for start_dt, end_dt in intervals[1:]:
        prev_start, prev_end = merged[-1]
        if start_dt <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end_dt))
        else:
            merged.append((start_dt, end_dt))

    total_days = sum((end_dt - start_dt).days for start_dt, end_dt in merged)
    return round(total_days / 365.25, 1)


def _suggest_verified_answer(
    field_obj: DetectedFormField,
    mapping: FieldMappingItem | None,
    question_type: str,
    category: str,
    normalized_payload: dict[str, Any],
) -> tuple[Any, str, bool, str | None]:
    """
    Generate a verified-data-only suggestion when directly supported by candidate records.
    Never invents missing data or personal disclosures.

    Returns:
        (suggested_answer, suggestion_source, is_uncertain, suggestion_reason)
    """
    if category in _NON_SUGGESTIBLE_CATEGORIES:
        return (
            None,
            "none",
            False,
            "Sensitive or job-specific preference cannot be inferred; candidate input required.",
        )

    # Reuse existing mapped/uncertain value if present (and type-compatible)
    if (
        mapping is not None
        and mapping.mapped_value not in (None, "")
        and field_obj.field_type != "file"
        and not (
            question_type == QuestionType.MULTIPLE_CHOICE.value
            and isinstance(mapping.mapped_value, str)
        )
    ):
        return (
            mapping.mapped_value,
            "candidate_profile",
            bool(mapping.requires_review or mapping.mapping_status == "uncertain"),
            mapping.reason or f"Suggested from verified profile ({mapping.candidate_source}).",
        )

    text = _searchable_question_text(field_obj)
    experiences: list[dict[str, Any]] = normalized_payload.get("experiences") or []
    skills: list[str] = normalized_payload.get("skills") or []

    # Years of experience numeric suggestion from verified Experience date intervals
    if (
        category == QuestionCategory.WORK_EXPERIENCE.value
        and question_type == QuestionType.NUMERIC.value
    ):
        if re.search(r"\b(how many years|years of experience)\b", text):
            years = _compute_verified_experience_years(experiences)
            if years is not None:
                return (
                    years,
                    "candidate_profile",
                    True,
                    "Calculated from verified work experience dates; please confirm.",
                )

    # Technical skills check for explicit "experience with <skill>" yes/no questions
    if category == QuestionCategory.TECHNICAL_SKILLS.value:
        skill_tokens = [s.lower() for s in skills if s]
        if question_type == QuestionType.YES_NO.value:
            matched_skills = [s for s in skills if s.lower() in text]
            if matched_skills:
                return (
                    "Yes",
                    "candidate_profile",
                    True,
                    f"Matched verified profile skill ({matched_skills[0]}); please confirm.",
                )
            return None, "none", False, "Skill requirement could not be verified automatically."

        if question_type == QuestionType.MULTIPLE_CHOICE.value and field_obj.options:
            matched_opts = [
                o.value or o.label
                for o in field_obj.options
                if o.label.strip().lower() in skill_tokens
                or o.value.strip().lower() in skill_tokens
            ]
            if matched_opts:
                return (
                    matched_opts,
                    "candidate_profile",
                    True,
                    "Matched verified skills from your candidate profile; please review.",
                )

    return None, "none", False, "No verified candidate profile value available."


def extract_application_questions(
    detected_fields: list[DetectedFormField],
    field_mappings: list[FieldMappingItem],
    normalized_payload: dict[str, Any],
    *,
    execution_results: list[dict[str, Any]] | None = None,
    existing_questions: list[dict[str, Any]] | None = None,
) -> list[ApplicationQuestion]:
    """
    Build the canonical list of screening/application & review-needed questions for a session,
    preserving any candidate answers or confirmations already persisted.
    """
    mapping_by_key = {m.field_key: m for m in field_mappings}
    exec_by_key = {
        str(r.get("field_key")): r for r in (execution_results or []) if r.get("field_key")
    }
    existing_by_key = {
        str(q.get("field_key")): q for q in (existing_questions or []) if q.get("field_key")
    }

    questions: list[ApplicationQuestion] = []

    for field_obj in detected_fields:
        if field_obj.field_type in ("submit", "button", "reset", "image", "file"):
            continue

        mapping = mapping_by_key.get(field_obj.field_key)
        exec_item = exec_by_key.get(field_obj.field_key)
        exec_status = str(exec_item.get("status", "")) if exec_item else ""

        category = classify_question_category(field_obj)
        question_type = detect_question_type(field_obj)

        is_screening_category = category in _NON_SUGGESTIBLE_CATEGORIES or category in (
            QuestionCategory.OTHER_JOB_SPECIFIC_QUESTIONS.value,
        )
        is_unanswered_or_review = (
            mapping is None
            or mapping.mapping_status in ("unmapped", "missing", "uncertain")
            or mapping.requires_review
            or exec_status
            in (
                "skipped_missing_value",
                "skipped_uncertain_mapping",
                "failed",
            )
            or field_obj.field_type in ("textarea", "radio", "select", "checkbox", "date")
        )

        # Skip confidently filled/verified ordinary contact fields (e.g. first_name, email)
        if not is_screening_category and not is_unanswered_or_review:
            continue

        suggested, sugg_src, is_uncertain, sugg_reason = _suggest_verified_answer(
            field_obj,
            mapping,
            question_type,
            category,
            normalized_payload,
        )

        options_list = [
            {"value": o.value, "label": o.label}
            for o in (field_obj.options or [])
            if o.value.strip() != "" or o.label.strip().lower() != "select..."
        ]

        # Preserve prior candidate-entered answer/confirmation when refreshing
        prev = existing_by_key.get(field_obj.field_key)
        if prev and prev.get("answer_source") == "candidate_provided":
            answer = prev.get("answer")
            answer_source = "candidate_provided"
            confirmed = bool(prev.get("confirmed", False))
            updated_at = prev.get("updated_at")
        elif prev and prev.get("confirmed"):
            answer = prev.get("answer")
            answer_source = str(prev.get("answer_source") or "profile_suggested")
            confirmed = True
            updated_at = prev.get("updated_at")
        else:
            answer = suggested
            answer_source = "profile_suggested" if suggested is not None else "none"
            confirmed = False
            updated_at = prev.get("updated_at") if prev else None

        questions.append(
            ApplicationQuestion(
                field_key=field_obj.field_key,
                question_text=field_obj.label,
                field_type=field_obj.field_type,
                question_type=question_type,
                question_category=category,
                required=field_obj.required,
                description=field_obj.description,
                placeholder=field_obj.placeholder,
                options=options_list,
                mapping_status=mapping.mapping_status if mapping else "unmapped",
                candidate_source=mapping.candidate_source if mapping else None,
                suggested_answer=suggested,
                suggestion_source=sugg_src,
                is_ai_generated=False,
                is_uncertain=is_uncertain,
                suggestion_reason=sugg_reason,
                answer=answer,
                answer_source=answer_source,
                confirmed=confirmed,
                updated_at=updated_at,
            )
        )

    return questions


def is_answer_present(answer: Any) -> bool:
    """Check if an answer value is non-empty."""
    if answer is None:
        return False
    if isinstance(answer, bool):
        return True
    if isinstance(answer, (int, float)):
        return True
    if isinstance(answer, str):
        return bool(answer.strip())
    if isinstance(answer, list):
        return len(answer) > 0
    return bool(answer)


def validate_and_normalize_answer(
    question: dict[str, Any],
    raw_answer: Any,
    *,
    require_if_required: bool = True,
) -> Any:
    """
    Strictly validate and normalize a candidate's answer against question type and constraints.
    Raises AnswerValidationError on any invalid input.
    """
    field_key = str(question.get("field_key") or "unknown")
    label = str(question.get("question_text") or field_key)
    q_type = str(question.get("question_type") or QuestionType.TEXT.value)
    required = bool(question.get("required", False))
    options: list[dict[str, Any]] = list(question.get("options") or [])

    if not is_answer_present(raw_answer):
        if required and require_if_required:
            raise AnswerValidationError(
                f"Required question '{label}' must be answered.",
                field_errors={field_key: f"Required question '{label}' cannot be empty."},
            )
        return None

    # 1. Yes / No validation
    if q_type == QuestionType.YES_NO.value:
        if isinstance(raw_answer, bool):
            normalized_yn = "Yes" if raw_answer else "No"
        elif isinstance(raw_answer, str):
            val_l = raw_answer.strip().lower()
            if val_l in ("yes", "y", "true", "1"):
                normalized_yn = "Yes"
            elif val_l in ("no", "n", "false", "0"):
                normalized_yn = "No"
            else:
                raise AnswerValidationError(
                    f"Question '{label}' expects a Yes/No response.",
                    field_errors={field_key: "Answer must be 'Yes' or 'No'."},
                )
        else:
            raise AnswerValidationError(
                f"Question '{label}' expects a Yes/No response.",
                field_errors={field_key: "Answer must be 'Yes' or 'No'."},
            )

        # Match exact option value/label if options exist
        if options:
            for opt in options:
                opt_val = str(opt.get("value") or "")
                opt_lbl = str(opt.get("label") or "")
                if (
                    opt_lbl.strip().lower() == normalized_yn.lower()
                    or opt_val.strip().lower() == normalized_yn.lower()
                ):
                    return opt_lbl or opt_val
        return normalized_yn

    # 2. Single choice validation
    if q_type == QuestionType.SINGLE_CHOICE.value:
        if not isinstance(raw_answer, str):
            raise AnswerValidationError(
                f"Question '{label}' expects a single selected option string.",
                field_errors={field_key: "Invalid option selection format."},
            )
        candidate_str = raw_answer.strip()
        if options:
            for opt in options:
                opt_val = str(opt.get("value") or "").strip()
                opt_lbl = str(opt.get("label") or "").strip()
                if candidate_str.lower() in (opt_val.lower(), opt_lbl.lower()):
                    return opt_val or opt_lbl
            allowed = ", ".join(str(o.get("label") or o.get("value")) for o in options)
            raise AnswerValidationError(
                f"Invalid option '{candidate_str}' for '{label}'.",
                field_errors={field_key: f"Must select one of the allowed options: {allowed}."},
            )
        return candidate_str

    # 3. Multiple choice validation
    if q_type == QuestionType.MULTIPLE_CHOICE.value:
        if not isinstance(raw_answer, list) or not all(isinstance(x, str) for x in raw_answer):
            raise AnswerValidationError(
                f"Question '{label}' expects a list of selected options.",
                field_errors={field_key: "Must provide a list of option values."},
            )
        cleaned_items = [x.strip() for x in raw_answer if x.strip()]
        if required and not cleaned_items:
            raise AnswerValidationError(
                f"Required multiple-choice question '{label}' must have at least one selection.",
                field_errors={field_key: "At least one option must be selected."},
            )
        if options:
            normalized_list: list[str] = []
            for item in cleaned_items:
                matched = None
                for opt in options:
                    opt_val = str(opt.get("value") or "").strip()
                    opt_lbl = str(opt.get("label") or "").strip()
                    if item.lower() in (opt_val.lower(), opt_lbl.lower()):
                        matched = opt_val or opt_lbl
                        break
                if matched is None:
                    raise AnswerValidationError(
                        f"Invalid selection '{item}' for '{label}'.",
                        field_errors={field_key: f"Selection '{item}' is not an allowed option."},
                    )
                if matched not in normalized_list:
                    normalized_list.append(matched)
            return normalized_list
        return cleaned_items

    # 4. Numeric validation
    if q_type == QuestionType.NUMERIC.value:
        if isinstance(raw_answer, bool):
            raise AnswerValidationError(
                f"Question '{label}' expects a numeric value.",
                field_errors={field_key: "Answer must be a valid number."},
            )
        try:
            num_val = float(str(raw_answer).strip())
        except ValueError:
            raise AnswerValidationError(
                f"Question '{label}' expects a numeric value.",
                field_errors={field_key: "Answer must be a valid number."},
            ) from None
        if not math.isfinite(num_val):
            raise AnswerValidationError(
                f"Question '{label}' expects a finite numeric value.",
                field_errors={field_key: "Answer must be a finite number."},
            )
        if num_val < 0:
            raise AnswerValidationError(
                f"Question '{label}' cannot have a negative value.",
                field_errors={field_key: "Numeric value cannot be negative."},
            )
        return int(num_val) if num_val.is_integer() else num_val

    # 5. Date validation (ISO YYYY-MM-DD)
    if q_type == QuestionType.DATE.value:
        if not isinstance(raw_answer, str):
            raise AnswerValidationError(
                f"Question '{label}' expects an ISO date (YYYY-MM-DD).",
                field_errors={field_key: "Date must be formatted as YYYY-MM-DD."},
            )
        date_str = raw_answer.strip()
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            raise AnswerValidationError(
                f"Invalid date '{date_str}' for '{label}'. Use YYYY-MM-DD format.",
                field_errors={
                    field_key: "Date must be a valid calendar date in YYYY-MM-DD format."
                },
            ) from None
        return date_str

    # 6. Text & Long-answer validation
    if not isinstance(raw_answer, str):
        raise AnswerValidationError(
            f"Question '{label}' expects a text answer.",
            field_errors={field_key: "Answer must be a text string."},
        )
    text_val = raw_answer.strip()
    max_len = (
        _MAX_LONG_TEXT_LEN if q_type == QuestionType.LONG_ANSWER.value else _MAX_SHORT_TEXT_LEN
    )
    if len(text_val) > max_len:
        raise AnswerValidationError(
            f"Answer for '{label}' exceeds maximum length of {max_len} characters.",
            field_errors={field_key: f"Answer must not exceed {max_len} characters."},
        )
    return text_val


def compute_review_status(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute review completion, required counts, and confirmation readiness."""
    total_questions = len(questions)
    required_questions = [q for q in questions if q.get("required")]
    answered_count = sum(1 for q in questions if is_answer_present(q.get("answer")))
    confirmed_count = sum(1 for q in questions if q.get("confirmed"))
    unanswered_required = [
        {
            "field_key": str(q.get("field_key")),
            "question_text": str(q.get("question_text")),
            "question_type": str(q.get("question_type")),
            "question_category": str(q.get("question_category")),
        }
        for q in required_questions
        if not is_answer_present(q.get("answer"))
    ]
    unconfirmed_required_count = sum(1 for q in required_questions if not q.get("confirmed"))
    all_required_answered = len(unanswered_required) == 0
    all_required_confirmed = all_required_answered and unconfirmed_required_count == 0
    return {
        "total_questions": total_questions,
        "required_questions_count": len(required_questions),
        "answered_count": answered_count,
        "confirmed_count": confirmed_count,
        "unanswered_required_count": len(unanswered_required),
        "unanswered_required_questions": unanswered_required,
        "all_required_answered": all_required_answered,
        "all_required_confirmed": all_required_confirmed,
        "ready_for_confirmation": all_required_confirmed,
        "submitted": False,
    }
