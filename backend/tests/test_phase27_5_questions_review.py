"""
Phase 27.5 Missing Answers Collection & Candidate Review Tests.

Covers:
- Missing & screening question detection (text, long_answer, yes_no, single_choice,
  multiple_choice, numeric, date) while keeping submit/file/confident contact inputs separate.
- Question classification across all 11 categories.
- Verified-only answer suggestions (never fabricating salary, notice period,
  work authorization, relocation, or behavioral answers) and uncertainty flags.
- Validation (required questions, text length, numeric, YYYY-MM-DD date, yes/no, allowed options).
- Authenticated API endpoints (/questions, /suggested-answers, /answers, /answers/{field_key},
  /answers/confirm, /review), session persistence, cross-user isolation (404), and state guards.
- Zero-submission safety invariant (submitted=False, draft_saved=True, no Application created).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.autofill import AutofillSession
from app.models.enums import (
    AutofillSessionStatus,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application
from app.services.autofill import (
    AnswerValidationError,
    BrowserPageSnapshot,
    DetectedFormField,
    FieldMappingItem,
    FieldOption,
    QuestionCategory,
    QuestionType,
    classify_question_category,
    compute_review_status,
    detect_question_type,
    extract_application_questions,
    extract_fields_from_raw_dom,
    validate_and_normalize_answer,
)
from tests.factories.candidate_factory import (
    CandidateProfileFactory,
    EducationFactory,
    SkillFactory,
)
from tests.helpers.auth import create_authenticated_headers, create_test_user

# =============================================================================
# 1. Unit Tests: Detection, Classification, Verified Suggestions & Validation
# =============================================================================


class TestPhase275QuestionDetectionAndClassification:
    """Verify DOM preservation, question typing, 11 categories, and non-fabrication rules."""

    def test_dom_extraction_preserves_date_field_type(self) -> None:
        raw_dom = [
            {
                "tag": "input",
                "fieldType": "date",
                "idAttr": "start_date",
                "nameAttr": "available_start_date",
                "label": "Earliest Available Start Date",
                "accessibleName": "Earliest Available Start Date",
                "required": True,
            }
        ]
        result = extract_fields_from_raw_dom(
            raw_dom,
            ats_provider="greenhouse",
            page_url="https://boards.greenhouse.io/acme/jobs/1",
            page_title="Engineer",
        )
        assert len(result.fields) == 1
        assert result.fields[0].field_type == "date"

    @pytest.mark.parametrize(
        ("field", "expected_type", "expected_category"),
        [
            (
                DetectedFormField("edu", "text", "University / College", "University", True),
                QuestionType.TEXT.value,
                QuestionCategory.EDUCATION.value,
            ),
            (
                DetectedFormField(
                    "exp_years", "number", "Years of Experience", "Years of Experience", True
                ),
                QuestionType.NUMERIC.value,
                QuestionCategory.WORK_EXPERIENCE.value,
            ),
            (
                DetectedFormField(
                    "skills_multi",
                    "checkbox",
                    "Select your primary programming languages",
                    "Skills",
                    False,
                    options=[FieldOption("python", "Python"), FieldOption("ts", "TypeScript")],
                ),
                QuestionType.MULTIPLE_CHOICE.value,
                QuestionCategory.TECHNICAL_SKILLS.value,
            ),
            (
                DetectedFormField(
                    "behavior",
                    "textarea",
                    "Describe a conflict you resolved on a team",
                    "Conflict story",
                    True,
                ),
                QuestionType.LONG_ANSWER.value,
                QuestionCategory.BEHAVIORAL_QUESTIONS.value,
            ),
            (
                DetectedFormField(
                    "why_company",
                    "textarea",
                    "Why do you want to work at Acme?",
                    "Motivation",
                    True,
                ),
                QuestionType.LONG_ANSWER.value,
                QuestionCategory.MOTIVATION_AND_COMPANY_INTEREST.value,
            ),
            (
                DetectedFormField(
                    "salary",
                    "number",
                    "Expected annual salary compensation (USD)?",
                    "Salary",
                    True,
                ),
                QuestionType.NUMERIC.value,
                QuestionCategory.SALARY_AND_COMPENSATION.value,
            ),
            (
                DetectedFormField(
                    "notice",
                    "text",
                    "What is your current notice period?",
                    "Notice period",
                    True,
                ),
                QuestionType.TEXT.value,
                QuestionCategory.AVAILABILITY_AND_NOTICE_PERIOD.value,
            ),
            (
                DetectedFormField(
                    "start_date",
                    "date",
                    "Earliest availability date to join",
                    "Start date",
                    True,
                ),
                QuestionType.DATE.value,
                QuestionCategory.AVAILABILITY_AND_NOTICE_PERIOD.value,
            ),
            (
                DetectedFormField(
                    "work_auth",
                    "radio",
                    "Are you legally authorized to work in the United States?",
                    "Work authorization",
                    True,
                    options=[FieldOption("yes", "Yes"), FieldOption("no", "No")],
                ),
                QuestionType.YES_NO.value,
                QuestionCategory.WORK_AUTHORIZATION.value,
            ),
            (
                DetectedFormField(
                    "reloc",
                    "select",
                    "Are you willing to relocate to San Francisco?",
                    "Relocation",
                    True,
                    options=[
                        FieldOption("yes", "Yes"),
                        FieldOption("remote_only", "Remote only"),
                    ],
                ),
                QuestionType.SINGLE_CHOICE.value,
                QuestionCategory.RELOCATION.value,
            ),
            (
                DetectedFormField("linkedin", "url", "LinkedIn Profile", "LinkedIn Profile", False),
                QuestionType.TEXT.value,
                QuestionCategory.CANDIDATE_PROFILE_INFORMATION.value,
            ),
            (
                DetectedFormField(
                    "referral", "text", "How did you hear about us?", "Source", False
                ),
                QuestionType.TEXT.value,
                QuestionCategory.OTHER_JOB_SPECIFIC_QUESTIONS.value,
            ),
        ],
    )
    def test_question_type_and_category_classification(
        self,
        field: DetectedFormField,
        expected_type: str,
        expected_category: str,
    ) -> None:
        assert detect_question_type(field) == expected_type
        assert classify_question_category(field) == expected_category

    def test_suggestions_use_verified_profile_only_and_never_fabricate_sensitive_answers(
        self,
    ) -> None:
        fields = [
            DetectedFormField("first_name", "text", "First Name", "First Name", True),
            DetectedFormField("school", "text", "University / College", "School", True),
            DetectedFormField("salary", "number", "Desired Salary Expectation", "Salary", True),
            DetectedFormField("notice", "text", "Notice Period", "Notice", True),
            DetectedFormField(
                "work_auth",
                "radio",
                "Are you legally authorized to work?",
                "Work auth",
                True,
                options=[FieldOption("yes", "Yes"), FieldOption("no", "No")],
            ),
            DetectedFormField(
                "relocate",
                "radio",
                "Are you willing to relocate?",
                "Relocation",
                False,
                options=[FieldOption("yes", "Yes"), FieldOption("no", "No")],
            ),
            DetectedFormField("why_us", "textarea", "Why join Acme?", "Why join", True),
            DetectedFormField("resume_file", "file", "Resume/CV", "Resume", True),
        ]
        mappings = [
            FieldMappingItem(
                "first_name",
                "First Name",
                "text",
                True,
                "contact.first_name",
                "Ada",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "school",
                "University / College",
                "text",
                True,
                "education.university",
                "Oxford University",
                "medium",
                "uncertain",
                requires_review=True,
                reason="Verify primary university",
            ),
        ]
        payload = {
            "contact": {"first_name": "Ada"},
            "education": [{"institution": "Oxford University", "degree": "BSc"}],
            "skills": ["Python", "FastAPI"],
            "experiences": [{"title": "Engineer", "company": "Analytical Engine Co"}],
        }

        questions = extract_application_questions(fields, mappings, payload)
        by_key = {q.field_key: q for q in questions}

        # Confidently mapped non-screening contact field & file upload excluded
        assert "first_name" not in by_key
        assert "resume_file" not in by_key

        # Verified profile suggestion preserved with uncertain marker for review
        assert by_key["school"].suggested_answer == "Oxford University"
        assert by_key["school"].suggestion_source == "candidate_profile"
        assert by_key["school"].is_ai_generated is False
        assert by_key["school"].is_uncertain is True

        # Sensitive / job-specific screening answers must NEVER be invented
        for non_fabricable in ("salary", "notice", "work_auth", "relocate", "why_us"):
            assert by_key[non_fabricable].suggested_answer is None
            assert by_key[non_fabricable].suggestion_source == "none"
            assert by_key[non_fabricable].answer is None
            assert by_key[non_fabricable].is_ai_generated is False

    def test_preserves_candidate_answers_when_refreshing_questions(self) -> None:
        fields = [DetectedFormField("notice", "text", "Notice Period", "Notice", True)]
        existing = [
            {
                "field_key": "notice",
                "answer": "30 days",
                "answer_source": "candidate_provided",
                "confirmed": True,
                "updated_at": "2026-12-16T10:00:00Z",
            }
        ]
        questions = extract_application_questions(fields, [], {}, existing_questions=existing)
        assert len(questions) == 1
        assert questions[0].answer == "30 days"
        assert questions[0].answer_source == "candidate_provided"
        assert questions[0].confirmed is True


class TestPhase275AnswerValidation:
    """Verify strict type, constraint, option, and required checks."""

    def test_required_empty_raises_validation_error(self) -> None:
        q = {
            "field_key": "why",
            "question_text": "Why join?",
            "question_type": "long_answer",
            "required": True,
        }
        with pytest.raises(AnswerValidationError) as exc_info:
            validate_and_normalize_answer(q, "   ")
        assert "why" in exc_info.value.field_errors

    def test_numeric_validation_and_normalization(self) -> None:
        q = {
            "field_key": "exp_years",
            "question_text": "Years of experience",
            "question_type": "numeric",
            "required": True,
        }
        assert validate_and_normalize_answer(q, "5") == 5
        assert validate_and_normalize_answer(q, 3.5) == 3.5

        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(q, "five years")
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(q, -2)

    def test_date_validation_iso_format(self) -> None:
        q = {
            "field_key": "start_date",
            "question_text": "Available start date",
            "question_type": "date",
            "required": True,
        }
        assert validate_and_normalize_answer(q, "2027-01-15") == "2027-01-15"
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(q, "01/15/2027")
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(q, "2027-02-30")

    def test_yes_no_and_choice_option_validation(self) -> None:
        yn_q = {
            "field_key": "auth",
            "question_text": "Work authorized?",
            "question_type": "yes_no",
            "required": True,
            "options": [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}],
        }
        assert validate_and_normalize_answer(yn_q, "yes") == "Yes"
        assert validate_and_normalize_answer(yn_q, False) == "No"
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(yn_q, "maybe")

        single_q = {
            "field_key": "reloc",
            "question_text": "Relocation preference",
            "question_type": "single_choice",
            "required": True,
            "options": [
                {"value": "remote", "label": "Remote Only"},
                {"value": "hybrid", "label": "Hybrid"},
            ],
        }
        assert validate_and_normalize_answer(single_q, "Remote Only") == "remote"
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(single_q, "On-site Mars")

        multi_q = {
            "field_key": "langs",
            "question_text": "Languages",
            "question_type": "multiple_choice",
            "required": True,
            "options": [
                {"value": "py", "label": "Python"},
                {"value": "ts", "label": "TypeScript"},
            ],
        }
        assert validate_and_normalize_answer(multi_q, ["Python", "py", "ts"]) == ["py", "ts"]
        with pytest.raises(AnswerValidationError):
            validate_and_normalize_answer(multi_q, ["py", "cobol"])

    def test_review_summary_status_tracks_required_and_confirmed_counts(self) -> None:
        questions = [
            {
                "field_key": "q1",
                "question_text": "Work auth",
                "question_type": "yes_no",
                "question_category": "work_authorization",
                "required": True,
                "answer": "Yes",
                "confirmed": True,
            },
            {
                "field_key": "q2",
                "question_text": "Salary",
                "question_type": "numeric",
                "question_category": "salary_and_compensation",
                "required": True,
                "answer": None,
                "confirmed": False,
            },
            {
                "field_key": "q3",
                "question_text": "Hobbies",
                "question_type": "text",
                "question_category": "other_job_specific_questions",
                "required": False,
                "answer": None,
                "confirmed": False,
            },
        ]
        summary = compute_review_status(questions)
        assert summary["total_questions"] == 3
        assert summary["required_questions_count"] == 2
        assert summary["answered_count"] == 1
        assert summary["confirmed_count"] == 1
        assert summary["unanswered_required_count"] == 1
        assert summary["all_required_answered"] is False
        assert summary["ready_for_confirmation"] is False
        assert summary["submitted"] is False


# =============================================================================
# 2. API Integration Tests: Questions, Suggestions, Saving, Confirmation & Safety
# =============================================================================


class _FakeInspectionContext:
    def __init__(self, dom_items: list[dict[str, Any]], url: str, title: str) -> None:
        self._dom_items = dom_items
        self._url = url
        self._title = title

    async def __aenter__(self) -> _FakeInspectionContext:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def navigate(self, url: str) -> BrowserPageSnapshot:
        return BrowserPageSnapshot(
            final_url=self._url,
            page_title=self._title,
            http_status=200,
        )

    @property
    def page(self) -> Any:
        return self


class TestPhase275QuestionsReviewAPI:
    """End-to-end integration tests for Phase 27.5 API routes, validation, & auth."""

    async def _setup_inspected_session(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> tuple[str, dict[str, str], dict[str, str]]:
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        profile = await CandidateProfileFactory.create(
            db_session,
            user_id=user.id,
            full_name="Katherine Johnson",
        )
        await SkillFactory.create(
            db_session,
            candidate_profile_id=profile.id,
            skill_name="Python",
        )
        await SkillFactory.create(
            db_session,
            candidate_profile_id=profile.id,
            skill_name="FastAPI",
        )
        await EducationFactory.create(
            db_session,
            candidate_profile_id=profile.id,
            institution="West Virginia State University",
            degree="BS Mathematics",
        )

        opp = Opportunity(
            title="Flight Trajectory Engineer",
            company="Orbital Systems",
            description="Mission critical systems",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.GREENHOUSE,
            source_id=f"gh-{uuid.uuid4()}",
            job_url="https://boards.greenhouse.io/orbital/jobs/998877",
            is_active=True,
        )
        db_session.add(opp)

        other_user, _ = await create_test_user(db_session)
        other_headers = create_authenticated_headers(other_user.id)
        await db_session.commit()

        raw_dom = [
            {
                "tag": "input",
                "fieldType": "text",
                "idAttr": "first_name",
                "nameAttr": "first_name",
                "label": "First Name *",
                "accessibleName": "First Name",
                "required": True,
                "autocomplete": "given-name",
            },
            {
                "tag": "input",
                "fieldType": "email",
                "idAttr": "email",
                "nameAttr": "email",
                "label": "Email *",
                "accessibleName": "Email",
                "required": True,
            },
            {
                "tag": "input",
                "fieldType": "checkbox",
                "idAttr": "skills_py",
                "nameAttr": "skills_multi",
                "label": "Python",
                "groupLabel": "Select your primary technical skills",
                "optionValue": "Python",
                "optionLabel": "Python",
                "accessibleName": "Python",
                "required": False,
            },
            {
                "tag": "input",
                "fieldType": "checkbox",
                "idAttr": "skills_fa",
                "nameAttr": "skills_multi",
                "label": "FastAPI",
                "groupLabel": "Select your primary technical skills",
                "optionValue": "FastAPI",
                "optionLabel": "FastAPI",
                "accessibleName": "FastAPI",
                "required": False,
            },
            {
                "tag": "input",
                "fieldType": "checkbox",
                "idAttr": "skills_rust",
                "nameAttr": "skills_multi",
                "label": "Rust",
                "groupLabel": "Select your primary technical skills",
                "optionValue": "Rust",
                "optionLabel": "Rust",
                "accessibleName": "Rust",
                "required": False,
            },
            {
                "tag": "input",
                "fieldType": "radio",
                "idAttr": "work_auth_yes",
                "nameAttr": "work_auth",
                "label": "Yes",
                "groupLabel": "Are you legally authorized to work in the United States? *",
                "optionValue": "yes",
                "optionLabel": "Yes",
                "accessibleName": "Yes",
                "required": True,
            },
            {
                "tag": "input",
                "fieldType": "radio",
                "idAttr": "work_auth_no",
                "nameAttr": "work_auth",
                "label": "No",
                "groupLabel": "Are you legally authorized to work in the United States? *",
                "optionValue": "no",
                "optionLabel": "No",
                "accessibleName": "No",
                "required": True,
            },
            {
                "tag": "input",
                "fieldType": "number",
                "idAttr": "salary",
                "nameAttr": "salary",
                "label": "Expected Annual Salary (USD) *",
                "accessibleName": "Expected Annual Salary",
                "required": True,
            },
            {
                "tag": "input",
                "fieldType": "date",
                "idAttr": "start_date",
                "nameAttr": "start_date",
                "label": "Available Start Date *",
                "accessibleName": "Available Start Date",
                "required": True,
            },
            {
                "tag": "textarea",
                "fieldType": "textarea",
                "idAttr": "why_role",
                "nameAttr": "why_role",
                "label": "Why are you interested in Orbital Systems?",
                "accessibleName": "Why Orbital",
                "required": False,
            },
        ]

        detection = extract_fields_from_raw_dom(
            raw_dom,
            ats_provider="greenhouse",
            page_url=opp.job_url,
            page_title="Flight Trajectory Engineer - Orbital Systems",
        )
        ctx = _FakeInspectionContext(raw_dom, opp.job_url, detection.page_title or "")

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=ctx,
            ),
            patch(
                "app.services.autofill.session_service.detect_application_form_fields",
                new=AsyncMock(return_value=detection),
            ),
        ):
            prep_res = await async_client.post(
                "/api/v1/autofill/prepare",
                headers=headers,
                json={"opportunity_id": str(opp.id)},
            )
            assert prep_res.status_code == 201
            session_id = prep_res.json()["id"]

            insp_res = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert insp_res.status_code == 200

        return session_id, headers, other_headers

    @pytest.mark.asyncio
    async def test_full_missing_answers_review_workflow_and_non_submission(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        session_id, headers, _ = await self._setup_inspected_session(async_client, db_session)

        # 1. GET /questions returns screening questions without fabricating personal answers
        q_res = await async_client.get(
            f"/api/v1/autofill/{session_id}/questions",
            headers=headers,
        )
        assert q_res.status_code == 200
        q_data = q_res.json()
        by_key = {q["field_key"]: q for q in q_data["questions"]}
        assert "first_name" not in by_key
        assert "work_auth" in by_key
        assert by_key["work_auth"]["question_type"] == "yes_no"
        assert by_key["work_auth"]["question_category"] == "work_authorization"
        assert by_key["work_auth"]["suggested_answer"] is None
        assert by_key["salary"]["suggested_answer"] is None
        assert by_key["start_date"]["question_type"] == "date"
        assert q_data["summary"]["unanswered_required_count"] == 3
        assert q_data["summary"]["submitted"] is False

        # 2. GET /suggested-answers returns verified skills suggestion only
        sugg_res = await async_client.get(
            f"/api/v1/autofill/{session_id}/suggested-answers",
            headers=headers,
        )
        assert sugg_res.status_code == 200
        sugg_keys = {s["field_key"]: s for s in sugg_res.json()["suggestions"]}
        assert "skills_multi" in sugg_keys
        assert set(sugg_keys["skills_multi"]["suggested_answer"]) == {"Python", "FastAPI"}
        assert sugg_keys["skills_multi"]["is_ai_generated"] is False
        assert "salary" not in sugg_keys
        assert "work_auth" not in sugg_keys

        # 3. Attempting full confirmation before required questions are answered fails (422)
        early_confirm = await async_client.post(
            f"/api/v1/autofill/{session_id}/answers/confirm",
            headers=headers,
            json={"confirm_all_answered": True},
        )
        assert early_confirm.status_code == 422

        # 4. POST /answers saves required & optional answers as draft (submitted remains False)
        save_res = await async_client.post(
            f"/api/v1/autofill/{session_id}/answers",
            headers=headers,
            json={
                "answers": [
                    {"field_key": "work_auth", "answer": "yes", "confirmed": False},
                    {"field_key": "salary", "answer": 185000, "confirmed": False},
                    {"field_key": "start_date", "answer": "2027-02-01", "confirmed": False},
                ],
                "confirm_all_provided": False,
            },
        )
        assert save_res.status_code == 200
        save_data = save_res.json()
        assert save_data["draft_saved"] is True
        assert save_data["submitted"] is False
        assert save_data["summary"]["all_required_answered"] is True
        assert save_data["summary"]["all_required_confirmed"] is False

        # 5. PUT /answers/{field_key} edits an answer and marks candidate_provided
        put_res = await async_client.put(
            f"/api/v1/autofill/{session_id}/answers/why_role",
            headers=headers,
            json={"answer": "Orbital flight math aligns with my background.", "confirmed": True},
        )
        assert put_res.status_code == 200
        put_by_key = {q["field_key"]: q for q in put_res.json()["questions"]}
        assert put_by_key["why_role"]["answer"] == "Orbital flight math aligns with my background."
        assert put_by_key["why_role"]["answer_source"] == "candidate_provided"
        assert put_by_key["why_role"]["confirmed"] is True

        # 6. POST /answers/confirm marks reviewed answers confirmed without submitting
        confirm_res = await async_client.post(
            f"/api/v1/autofill/{session_id}/answers/confirm",
            headers=headers,
            json={"confirm_all_answered": True},
        )
        assert confirm_res.status_code == 200
        confirm_data = confirm_res.json()
        assert confirm_data["draft_saved"] is True
        assert confirm_data["submitted"] is False
        assert confirm_data["status"] != AutofillSessionStatus.SUBMITTED_VERIFIED.value
        assert confirm_data["summary"]["all_required_confirmed"] is True
        assert confirm_data["summary"]["ready_for_confirmation"] is True

        # 7. GET /review & GET /{session_id} verify DB persistence & zero Application records
        review_res = await async_client.get(
            f"/api/v1/autofill/{session_id}/review",
            headers=headers,
        )
        assert review_res.status_code == 200
        assert review_res.json()["summary"]["ready_for_confirmation"] is True
        assert review_res.json()["submitted"] is False

        sess_res = await async_client.get(
            f"/api/v1/autofill/{session_id}",
            headers=headers,
        )
        assert sess_res.status_code == 200
        assert sess_res.json()["review_summary"]["ready_for_confirmation"] is True
        assert len(sess_res.json()["questions"]) >= 4

        apps_result = await db_session.execute(
            select(Application).where(
                Application.opportunity_id == uuid.UUID(sess_res.json()["opportunity_id"])
            )
        )
        assert apps_result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_validation_ownership_and_state_guard_errors(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        session_id, headers, other_headers = await self._setup_inspected_session(
            async_client, db_session
        )

        # Unauthenticated rejected
        unauth = await async_client.get(f"/api/v1/autofill/{session_id}/questions")
        assert unauth.status_code == 401

        # Cross-candidate isolation (404 across all Phase 27.5 endpoints)
        for method, path, body in [
            ("GET", f"/api/v1/autofill/{session_id}/questions", None),
            ("GET", f"/api/v1/autofill/{session_id}/suggested-answers", None),
            ("GET", f"/api/v1/autofill/{session_id}/review", None),
            (
                "POST",
                f"/api/v1/autofill/{session_id}/answers",
                {"answers": [{"field_key": "work_auth", "answer": "yes"}]},
            ),
            (
                "PUT",
                f"/api/v1/autofill/{session_id}/answers/work_auth",
                {"answer": "yes"},
            ),
            ("POST", f"/api/v1/autofill/{session_id}/answers/confirm", {}),
        ]:
            resp = await async_client.request(method, path, headers=other_headers, json=body)
            assert resp.status_code == 404

        # Invalid date format rejected (422)
        bad_date = await async_client.put(
            f"/api/v1/autofill/{session_id}/answers/start_date",
            headers=headers,
            json={"answer": "tomorrow"},
        )
        assert bad_date.status_code == 422

        # Unknown field_key rejected (422)
        unknown_key = await async_client.put(
            f"/api/v1/autofill/{session_id}/answers/non_existent_q",
            headers=headers,
            json={"answer": "test"},
        )
        assert unknown_key.status_code == 422

        # Confirming empty answer explicitly rejected (422)
        confirm_empty = await async_client.post(
            f"/api/v1/autofill/{session_id}/answers/confirm",
            headers=headers,
            json={"field_keys": ["salary"]},
        )
        assert confirm_empty.status_code == 422

        # Cancelled session blocks mutations (409)
        cancel_res = await async_client.post(
            f"/api/v1/autofill/{session_id}/cancel",
            headers=headers,
        )
        assert cancel_res.status_code == 200
        mut_cancelled = await async_client.post(
            f"/api/v1/autofill/{session_id}/answers",
            headers=headers,
            json={"answers": [{"field_key": "work_auth", "answer": "yes"}]},
        )
        assert mut_cancelled.status_code == 409

        # Expired session blocks mutations (409)
        sess_row = (
            await db_session.execute(
                select(AutofillSession).where(AutofillSession.id == uuid.UUID(session_id))
            )
        ).scalar_one()
        sess_row.status = AutofillSessionStatus.CANDIDATE_REVIEW.value
        sess_row.expires_at = datetime.now(UTC) - timedelta(minutes=5)
        await db_session.commit()

        mut_expired = await async_client.put(
            f"/api/v1/autofill/{session_id}/answers/work_auth",
            headers=headers,
            json={"answer": "yes"},
        )
        assert mut_expired.status_code == 409
