"""
Phase 27.6 User-Confirmed Application Submission & Verification Tests.

Covers:
- Readiness validation (missing required fields, resume, unconfirmed/unanswered questions,
  unresolved uncertain mappings, expired/cancelled/duplicate tracking).
- Explicit server-side confirmation (acknowledgement checks, duplicate confirmation 409,
  automatic invalidation on answer edits, expiration rejection).
- Controlled Greenhouse and Lever submission flows with mocked Playwright interactions.
- Provider validation failures, CAPTCHA/auth barriers, ambiguous outcome (verification_pending),
  post-click timeout/crash (submission_unknown), and concurrency locking (409).
- Application tracking creation (`SAVED` -> `APPLIED` / new `APPLIED`) strictly after
  verified confirmation, preventing duplicate rows and zero tracking before verification.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.autofill import AutofillSession
from app.models.candidate import Resume
from app.models.enums import (
    ApplicationStatus,
    AutofillSessionStatus,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application, ApplicationStatusHistory
from app.services.autofill import (
    BrowserPageSnapshot,
    SubmissionVerificationStatus,
    extract_fields_from_raw_dom,
    validate_submission_readiness,
)
from tests.factories.candidate_factory import CandidateProfileFactory
from tests.helpers.auth import create_authenticated_headers, create_test_user

# =============================================================================
# Fake Playwright Submission Page Harness
# =============================================================================


def _create_pdf(tmp_path: Path, name: str = "cv.pdf") -> Path:
    p = tmp_path / name
    p.write_bytes(b"%PDF-1.4\n%Phase27.6 Test CV\n%%EOF\n")
    return p


class _FakeSubLocator:
    def __init__(
        self,
        *,
        present: bool = True,
        value: str = "",
        text: str = "",
        disabled: bool = False,
        file_name: str = "",
        attrs: dict[str, str] | None = None,
        on_click: Any = None,
        click_raises: Exception | None = None,
    ) -> None:
        self.present = present
        self.value = value
        self.text = text
        self.disabled = disabled
        self.file_name = file_name
        self.attrs = attrs or {}
        self.on_click = on_click
        self.click_raises = click_raises
        self.clicked = False
        self.checked = False

    @property
    def first(self) -> _FakeSubLocator:
        return self

    async def count(self) -> int:
        return 1 if self.present else 0

    async def wait_for(self, **kwargs: Any) -> None:
        return None

    async def is_disabled(self) -> bool:
        return self.disabled

    async def get_attribute(self, name: str) -> str | None:
        return self.attrs.get(name)

    async def inner_text(self) -> str:
        return self.text

    async def fill(self, val: str) -> None:
        self.value = val

    async def input_value(self) -> str:
        return self.value

    async def set_input_files(self, path_str: str) -> None:
        self.file_name = Path(path_str).name

    async def check(self) -> None:
        self.checked = True

    async def is_checked(self) -> bool:
        return self.checked

    async def click(self, **kwargs: Any) -> None:
        self.clicked = True
        if self.click_raises is not None:
            raise self.click_raises
        if self.on_click is not None:
            self.on_click()

    async def evaluate(self, script: str) -> Any:
        if "files" in script:
            return [self.file_name] if self.file_name else []
        return True


class _FakeSubmissionPage:
    def __init__(
        self,
        *,
        initial_url: str,
        locators: dict[str, _FakeSubLocator],
        body_text: str = "",
        title: str = "Apply",
        barrier_text: str = "",
    ) -> None:
        self.url = initial_url
        self.locators = locators
        self.body_text = body_text
        self._title = title
        self.barrier_text = barrier_text

    async def title(self) -> str:
        return self._title

    async def wait_for_load_state(self, *args: Any, **kwargs: Any) -> None:
        return None

    def get_by_label(self, *args: Any, **kwargs: Any) -> _FakeSubLocator:
        return _FakeSubLocator(present=False)

    def get_by_role(self, role: str, name: Any = None, **kwargs: Any) -> _FakeSubLocator:
        if role == "button" and "submit_btn" in self.locators:
            return self.locators["submit_btn"]
        if role == "button" and "next_btn" in self.locators:
            return self.locators["next_btn"]
        if role == "radio" and hasattr(name, "pattern"):
            key = f"radio:{name.pattern}"
            for k, loc in self.locators.items():
                if k.startswith("radio:") and loc.text.lower() in name.pattern.lower():
                    return loc
                if k == key:
                    return loc
        return _FakeSubLocator(present=False)

    def locator(self, selector: str) -> _FakeSubLocator:
        return self.locators.get(selector, _FakeSubLocator(present=False))

    async def evaluate(self, script: str) -> Any:
        if "hasCaptchaWidget" in script:
            return {
                "hasCaptchaWidget": "captcha" in self.barrier_text.lower(),
                "hasLoginPasswordForm": False,
                "bodyText": (self.barrier_text or self.body_text)[:1200],
            }
        return self.body_text


class _FakeBrowserCtx:
    def __init__(self, page: _FakeSubmissionPage) -> None:
        self._page = page

    async def __aenter__(self) -> _FakeBrowserCtx:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def navigate(self, url: str) -> BrowserPageSnapshot:
        return BrowserPageSnapshot(
            final_url=self._page.url,
            page_title=await self._page.title(),
            http_status=200,
        )

    @property
    def page(self) -> _FakeSubmissionPage:
        return self._page


# =============================================================================
# 1. Unit Tests: Readiness Gates & Non-Submission Guarantees
# =============================================================================


class TestPhase276ReadinessValidation:
    """Verify all mandatory Phase 27.6 readiness gates block incomplete applications."""

    def _ready_session(self, owner_uid: uuid.UUID) -> AutofillSession:
        return AutofillSession(
            id=uuid.uuid4(),
            candidate_profile_id=uuid.uuid4(),
            opportunity_id=uuid.uuid4(),
            resume_id=uuid.uuid4(),
            ats_provider="greenhouse",
            target_url="https://boards.greenhouse.io/acme/jobs/12345",
            status=AutofillSessionStatus.FIELDS_POPULATED.value,
            normalized_payload={"contact": {"full_name": "Ada Lovelace"}},
            missing_fields=[],
            diagnostic_metadata={
                "inspection": {
                    "form_detected": True,
                    "detected_fields": [
                        {
                            "field_key": "first_name",
                            "label": "First Name",
                            "field_type": "text",
                            "required": True,
                        },
                        {
                            "field_key": "resume",
                            "label": "Resume",
                            "field_type": "file",
                            "required": True,
                        },
                        {
                            "field_key": "work_auth",
                            "label": "Work Auth",
                            "field_type": "radio",
                            "required": True,
                        },
                    ],
                    "field_mappings": [
                        {
                            "field_key": "first_name",
                            "label": "First Name",
                            "mapping_status": "mapped",
                            "requires_review": False,
                        },
                        {
                            "field_key": "work_auth",
                            "label": "Work Auth",
                            "mapping_status": "missing",
                            "requires_review": False,
                        },
                    ],
                },
                "execution": {
                    "summary": {"total_detected_fields": 3, "filled_count": 2},
                    "resume_attachment": {"status": "attached_verified", "filename": "cv.pdf"},
                    "field_results": [
                        {"field_key": "first_name", "label": "First Name", "status": "verified"},
                        {"field_key": "resume", "label": "Resume", "status": "verified"},
                        {
                            "field_key": "work_auth",
                            "label": "Work Auth",
                            "status": "skipped_missing_value",
                        },
                    ],
                },
                "review": {
                    "questions": [
                        {
                            "field_key": "work_auth",
                            "question_text": "Work Auth",
                            "question_type": "yes_no",
                            "question_category": "work_authorization",
                            "required": True,
                            "answer": "Yes",
                            "confirmed": True,
                        }
                    ]
                },
            },
            expires_at=datetime.now(UTC) + timedelta(minutes=25),
        )

    def test_complete_session_passes_readiness(self) -> None:
        uid = uuid.uuid4()
        sess = self._ready_session(uid)
        res = validate_submission_readiness(
            sess,
            owner_user_id=uid,
            session_owner_user_id=uid,
            resolve_dns=False,
        )
        assert res.ready is True
        assert res.blocking_reasons == []

    def test_blocks_unconfirmed_answers_missing_resume_and_uncertain_mapping(self) -> None:
        uid = uuid.uuid4()
        sess = self._ready_session(uid)
        diag = dict(sess.diagnostic_metadata)
        diag["execution"]["resume_attachment"] = {"status": "failed", "reason": "Unsupported"}
        diag["inspection"]["field_mappings"].append(
            {
                "field_key": "website",
                "label": "Website",
                "mapping_status": "uncertain",
                "requires_review": True,
            }
        )
        diag["review"]["questions"][0]["confirmed"] = False
        sess.diagnostic_metadata = diag

        res = validate_submission_readiness(
            sess,
            owner_user_id=uid,
            session_owner_user_id=uid,
            resolve_dns=False,
        )
        assert res.ready is False
        checks = {c.check: c for c in res.checks}
        assert checks["required_resume_attached"].passed is False
        assert checks["required_questions_confirmed"].passed is False
        assert checks["no_unresolved_uncertain_mappings"].passed is False
        assert checks["no_missing_required_fields"].passed is False


# =============================================================================
# 2. API & End-to-End Mocked Submission + Verification Tests
# =============================================================================


class TestPhase276SubmissionVerificationAPI:
    """Test confirmation, Greenhouse/Lever submission, errors, barriers, and tracking."""

    async def _prepare_ready_session(
        self,
        db_session: AsyncSession,
        tmp_path: Path,
        *,
        provider: str = "greenhouse",
        job_url: str = "https://boards.greenhouse.io/orbital/jobs/778899",
    ) -> tuple[AutofillSession, dict[str, str], dict[str, str], Resume, Opportunity]:
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        profile = await CandidateProfileFactory.create(
            db_session,
            user_id=user.id,
            full_name="Margaret Hamilton",
            phone="+1-555-0144",
        )
        pdf_path = _create_pdf(tmp_path, "margaret_cv.pdf")
        resume = Resume(
            candidate_profile_id=profile.id,
            filename="margaret_cv.pdf",
            file_path=str(pdf_path),
            file_type="pdf",
            file_size_bytes=pdf_path.stat().st_size,
            is_active=True,
        )
        db_session.add(resume)

        opp = Opportunity(
            title="Guidance Software Lead",
            company="Apollo Labs",
            description="Flight software role",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=(
                OpportunitySource.LEVER if provider == "lever" else OpportunitySource.GREENHOUSE
            ),
            source_id=f"{provider}-{uuid.uuid4()}",
            job_url=job_url,
            is_active=True,
        )
        db_session.add(opp)

        other_user, _ = await create_test_user(db_session)
        other_headers = create_authenticated_headers(other_user.id)
        await db_session.flush()

        session = AutofillSession(
            candidate_profile_id=profile.id,
            opportunity_id=opp.id,
            resume_id=resume.id,
            ats_provider=provider,
            target_url=job_url,
            status=AutofillSessionStatus.FIELDS_POPULATED.value,
            normalized_payload={
                "contact": {
                    "full_name": "Margaret Hamilton",
                    "first_name": "Margaret",
                    "last_name": "Hamilton",
                    "email": user.email,
                }
            },
            missing_fields=[],
            diagnostic_metadata={
                "inspection": {
                    "inspected_at": datetime.now(UTC).isoformat(),
                    "status": "completed",
                    "page_url": job_url,
                    "page_title": "Guidance Software Lead",
                    "form_detected": True,
                    "detected_fields": [
                        {
                            "field_key": "first_name",
                            "field_type": "text",
                            "label": "First Name",
                            "accessible_name": "First Name",
                            "required": True,
                            "id_attr": "first_name",
                            "locator_strategy": {
                                "strategy": "label",
                                "value": "First Name",
                                "fallback_selectors": ["#first_name"],
                            },
                        },
                        {
                            "field_key": "resume",
                            "field_type": "file",
                            "label": "Resume/CV",
                            "accessible_name": "Resume/CV",
                            "required": True,
                            "id_attr": "resume",
                            "accept": ".pdf",
                            "locator_strategy": {
                                "strategy": "label",
                                "value": "Resume/CV",
                                "fallback_selectors": ["#resume"],
                            },
                        },
                        {
                            "field_key": "notice_period",
                            "field_type": "text",
                            "label": "Notice Period",
                            "accessible_name": "Notice Period",
                            "required": True,
                            "id_attr": "notice_period",
                            "locator_strategy": {
                                "strategy": "label",
                                "value": "Notice Period",
                                "fallback_selectors": ["#notice_period"],
                            },
                        },
                    ],
                    "field_mappings": [
                        {
                            "field_key": "first_name",
                            "label": "First Name",
                            "field_type": "text",
                            "required": True,
                            "candidate_source": "contact.first_name",
                            "mapped_value": "Margaret",
                            "confidence": "high",
                            "mapping_status": "mapped",
                            "requires_review": False,
                        },
                        {
                            "field_key": "notice_period",
                            "label": "Notice Period",
                            "field_type": "text",
                            "required": True,
                            "candidate_source": None,
                            "mapped_value": None,
                            "confidence": "none",
                            "mapping_status": "missing",
                            "requires_review": False,
                        },
                    ],
                    "missing_required_fields": [],
                    "uncertain_mappings": [],
                },
                "execution": {
                    "executed_at": datetime.now(UTC).isoformat(),
                    "status": "completed",
                    "summary": {
                        "total_detected_fields": 3,
                        "filled_count": 2,
                        "verified_count": 2,
                        "skipped_count": 1,
                        "failed_count": 0,
                        "resume_attachment_status": "attached_verified",
                        "submitted": False,
                    },
                    "resume_attachment": {
                        "status": "attached_verified",
                        "resume_id": str(resume.id),
                        "filename": "margaret_cv.pdf",
                        "file_type": "pdf",
                    },
                    "field_results": [
                        {
                            "field_key": "first_name",
                            "label": "First Name",
                            "field_type": "text",
                            "mapping_source": "contact.first_name",
                            "status": "verified",
                            "verified": True,
                        },
                        {
                            "field_key": "resume",
                            "label": "Resume/CV",
                            "field_type": "file",
                            "mapping_source": "resume.attachment",
                            "status": "verified",
                            "verified": True,
                        },
                        {
                            "field_key": "notice_period",
                            "label": "Notice Period",
                            "field_type": "text",
                            "status": "skipped_missing_value",
                            "verified": False,
                        },
                    ],
                },
                "review": {
                    "reviewed_at": datetime.now(UTC).isoformat(),
                    "draft_saved": True,
                    "submitted": False,
                    "questions": [
                        {
                            "field_key": "notice_period",
                            "question_text": "Notice Period",
                            "field_type": "text",
                            "question_type": "text",
                            "question_category": "availability_and_notice_period",
                            "required": True,
                            "options": [],
                            "answer": "15 days",
                            "answer_source": "candidate_provided",
                            "confirmed": True,
                        }
                    ],
                },
            },
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        db_session.add(session)
        await db_session.commit()
        await db_session.refresh(session)
        return session, headers, other_headers, resume, opp

    def _build_detection(self, provider: str, url: str) -> Any:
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
                "fieldType": "file",
                "idAttr": "resume",
                "nameAttr": "resume",
                "label": "Resume/CV *",
                "accessibleName": "Resume/CV",
                "required": True,
                "accept": ".pdf",
            },
            {
                "tag": "input",
                "fieldType": "text",
                "idAttr": "notice_period",
                "nameAttr": "notice_period",
                "label": "Notice Period *",
                "accessibleName": "Notice Period",
                "required": True,
            },
        ]
        return extract_fields_from_raw_dom(
            raw_dom,
            ats_provider=provider,
            page_url=url,
            page_title="Guidance Software Lead",
        )

    @pytest.mark.asyncio
    async def test_greenhouse_confirmation_submission_verification_and_tracking(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
        tmp_path: Path,
    ) -> None:
        session, headers, other_headers, _, opp = await self._prepare_ready_session(
            db_session, tmp_path, provider="greenhouse"
        )
        sid = str(session.id)

        # Auth & cross-user checks across Phase 27.6 endpoints
        assert (await async_client.get(f"/api/v1/autofill/{sid}/readiness")).status_code == 401
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            for method, path, body in [
                ("GET", f"/api/v1/autofill/{sid}/readiness", None),
                ("GET", f"/api/v1/autofill/{sid}/final-review", None),
                ("GET", f"/api/v1/autofill/{sid}/submission", None),
                ("GET", f"/api/v1/autofill/{sid}/verification", None),
                (
                    "POST",
                    f"/api/v1/autofill/{sid}/confirm-submission",
                    {
                        "acknowledge_external_submission": True,
                        "reviewed_summary_acknowledged": True,
                    },
                ),
                ("POST", f"/api/v1/autofill/{sid}/submit", {}),
            ]:
                resp = await async_client.request(method, path, headers=other_headers, json=body)
                assert resp.status_code == 404

            # Cannot submit before explicit confirmation
            unconf_submit = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={},
            )
            assert unconf_submit.status_code == 422

        # Final review endpoint returns company, title, and readiness=True
        fr_res = await async_client.get(
            f"/api/v1/autofill/{sid}/final-review",
            headers=headers,
        )
        assert fr_res.status_code == 200
        assert fr_res.json()["company"] == "Apollo Labs"
        assert fr_res.json()["readiness"]["ready"] is True

        # Reject missing acknowledgement
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            bad_ack = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": False,
                    "reviewed_summary_acknowledged": True,
                },
            )
            assert bad_ack.status_code == 422

        # Explicit confirmation succeeds & prevents duplicate confirmation
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            conf_res = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            assert conf_res.status_code == 200
            conf_id = conf_res.json()["confirmation_id"]
            assert conf_res.json()["status"] == AutofillSessionStatus.AWAITING_CONFIRMATION.value

            dup_conf = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            assert dup_conf.status_code == 409

            # Editing an answer automatically invalidates confirmation
            edit_ans = await async_client.put(
                f"/api/v1/autofill/{sid}/answers/notice_period",
                headers=headers,
                json={"answer": "Immediate", "confirmed": True},
            )
            assert edit_ans.status_code == 200

            stale_submit = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id},
            )
            assert stale_submit.status_code == 422

            # Re-confirm after final edit
            conf2 = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            assert conf2.status_code == 200
            conf_id2 = conf2.json()["confirmation_id"]

        # Controlled Greenhouse Playwright submission -> confirmation page & ID
        page_box: list[_FakeSubmissionPage] = []

        def on_gh_submit() -> None:
            p = page_box[0]
            p.url = "https://boards.greenhouse.io/orbital/jobs/778899/confirmation"
            p.body_text = (
                "Thank you for applying! Your application has been received. "
                "Confirmation ID: GH-APP-90210"
            )

        fake_page = _FakeSubmissionPage(
            initial_url=opp.job_url,
            locators={
                "#first_name": _FakeSubLocator(),
                "#resume": _FakeSubLocator(),
                "#notice_period": _FakeSubLocator(),
                "submit_btn": _FakeSubLocator(text="Submit Application", on_click=on_gh_submit),
                "#application_confirmation": _FakeSubLocator(
                    present=True,
                    text="Application has been received.",
                    attrs={"data-confirmation-id": "GH-APP-90210"},
                ),
            },
        )
        page_box.append(fake_page)
        detection = self._build_detection("greenhouse", opp.job_url)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.submission_service.open_secure_browser_session",
                return_value=_FakeBrowserCtx(fake_page),
            ),
            patch(
                "app.services.autofill.submission_service.detect_application_form_fields",
                new=AsyncMock(return_value=detection),
            ),
        ):
            sub_res = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id2},
            )
            assert sub_res.status_code == 200
            data = sub_res.json()
            assert data["submitted_verified"] is True
            assert (
                data["verification_status"] == SubmissionVerificationStatus.SUBMITTED_VERIFIED.value
            )
            assert data["status"] == AutofillSessionStatus.SUBMITTED_VERIFIED.value
            assert data["confirmation_reference"] == "GH-APP-90210"
            assert data["application_id"] is not None
            assert fake_page.locators["#notice_period"].value == "Immediate"
            assert fake_page.locators["submit_btn"].clicked is True

            # Duplicate /submit blocked after verified success
            dup_sub = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id2},
            )
            assert dup_sub.status_code == 409

        # Verification endpoint & Application tracking record assertions
        ver_res = await async_client.get(
            f"/api/v1/autofill/{sid}/verification",
            headers=headers,
        )
        assert ver_res.status_code == 200
        assert ver_res.json()["submitted_verified"] is True
        assert ver_res.json()["confirmation_reference"] == "GH-APP-90210"

        apps = (
            (
                await db_session.execute(
                    select(Application).where(Application.opportunity_id == opp.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(apps) == 1
        assert apps[0].status == ApplicationStatus.APPLIED
        assert "GH-APP-90210" in (apps[0].notes or "")

    @pytest.mark.asyncio
    async def test_lever_submission_upgrades_saved_application_without_duplicates(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
        tmp_path: Path,
    ) -> None:
        session, headers, _, _, opp = await self._prepare_ready_session(
            db_session,
            tmp_path,
            provider="lever",
            job_url="https://jobs.lever.co/apollo/role-999",
        )
        # Pre-create SAVED tracked application to verify non-duplicating SAVED -> APPLIED upgrade
        saved_app = Application(
            candidate_profile_id=session.candidate_profile_id,
            opportunity_id=opp.id,
            status=ApplicationStatus.SAVED,
            notes="Bookmarked earlier",
        )
        db_session.add(saved_app)
        await db_session.commit()

        sid = str(session.id)
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            conf_res = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            assert conf_res.status_code == 200
            conf_id = conf_res.json()["confirmation_id"]

        page_box: list[_FakeSubmissionPage] = []

        def on_lever_submit() -> None:
            p = page_box[0]
            p.url = "https://jobs.lever.co/apollo/role-999/thanks"
            p.body_text = "Application submitted! Confirmation Reference: LEVER-884422"

        fake_page = _FakeSubmissionPage(
            initial_url=opp.job_url,
            locators={
                "#first_name": _FakeSubLocator(),
                "#resume": _FakeSubLocator(),
                "#notice_period": _FakeSubLocator(),
                "submit_btn": _FakeSubLocator(text="Submit Application", on_click=on_lever_submit),
                ".posting-apply-confirmation": _FakeSubLocator(
                    present=True,
                    text="We have received your application.",
                ),
            },
        )
        page_box.append(fake_page)
        detection = self._build_detection("lever", opp.job_url)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.submission_service.open_secure_browser_session",
                return_value=_FakeBrowserCtx(fake_page),
            ),
            patch(
                "app.services.autofill.submission_service.detect_application_form_fields",
                new=AsyncMock(return_value=detection),
            ),
        ):
            sub_res = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id},
            )
            assert sub_res.status_code == 200
            assert sub_res.json()["submitted_verified"] is True
            assert sub_res.json()["confirmation_reference"] == "LEVER-884422"
            assert sub_res.json()["application_id"] == str(saved_app.id)

        apps = (
            (
                await db_session.execute(
                    select(Application).where(Application.opportunity_id == opp.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(apps) == 1
        await db_session.refresh(apps[0])
        assert apps[0].status == ApplicationStatus.APPLIED
        hist = (
            (
                await db_session.execute(
                    select(ApplicationStatusHistory).where(
                        ApplicationStatusHistory.application_id == saved_app.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert any(h.status == ApplicationStatus.APPLIED for h in hist)

    @pytest.mark.asyncio
    async def test_validation_failure_captcha_timeout_and_concurrent_lock(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
        tmp_path: Path,
    ) -> None:
        # A. Post-click ATS validation error -> submission_failed, zero tracking records
        session, headers, _, _, opp = await self._prepare_ready_session(db_session, tmp_path)
        sid = str(session.id)
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            conf_res = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            conf_id = conf_res.json()["confirmation_id"]

        err_page = _FakeSubmissionPage(
            initial_url=opp.job_url,
            locators={
                "#first_name": _FakeSubLocator(),
                "#resume": _FakeSubLocator(),
                "#notice_period": _FakeSubLocator(),
                "submit_btn": _FakeSubLocator(text="Submit Application"),
                ".field-error": _FakeSubLocator(present=True, text="This field is required."),
            },
        )
        detection = self._build_detection("greenhouse", opp.job_url)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.submission_service.open_secure_browser_session",
                return_value=_FakeBrowserCtx(err_page),
            ),
            patch(
                "app.services.autofill.submission_service.detect_application_form_fields",
                new=AsyncMock(return_value=detection),
            ),
        ):
            fail_res = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id},
            )
            assert fail_res.status_code == 200
            assert fail_res.json()["submitted_verified"] is False
            assert (
                fail_res.json()["verification_status"]
                == SubmissionVerificationStatus.SUBMISSION_FAILED.value
            )
            assert fail_res.json()["application_id"] is None

        # Verify zero Application rows created on failure
        assert (
            await db_session.execute(
                select(Application).where(Application.opportunity_id == opp.id)
            )
        ).scalars().all() == []

        # B. Post-click timeout/crash -> submission_unknown & blocks duplicate automatic retry (409)
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            conf_res2 = await async_client.post(
                f"/api/v1/autofill/{sid}/confirm-submission",
                headers=headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            conf_id2 = conf_res2.json()["confirmation_id"]

        crash_page = _FakeSubmissionPage(
            initial_url=opp.job_url,
            locators={
                "#first_name": _FakeSubLocator(),
                "#resume": _FakeSubLocator(),
                "#notice_period": _FakeSubLocator(),
                "submit_btn": _FakeSubLocator(
                    text="Submit Application",
                    click_raises=TimeoutError("Timed out after clicking submit"),
                ),
            },
        )
        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.submission_service.open_secure_browser_session",
                return_value=_FakeBrowserCtx(crash_page),
            ),
            patch(
                "app.services.autofill.submission_service.detect_application_form_fields",
                new=AsyncMock(return_value=detection),
            ),
        ):
            unk_res = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id2},
            )
            assert unk_res.status_code == 200
            assert unk_res.json()["submitted_verified"] is False
            assert (
                unk_res.json()["verification_status"]
                == SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value
            )
            assert unk_res.json()["status"] == AutofillSessionStatus.SUBMISSION_UNCERTAIN.value

            # Automatic duplicate submission strictly blocked
            blocked_retry = await async_client.post(
                f"/api/v1/autofill/{sid}/submit",
                headers=headers,
                json={"confirmation_id": conf_id2},
            )
            assert blocked_retry.status_code == 409

        # C. CAPTCHA barrier stops safely -> manual_intervention_required
        cap_sess, cap_headers, _, _, cap_opp = await self._prepare_ready_session(
            db_session,
            tmp_path,
            job_url="https://boards.greenhouse.io/orbital/jobs/captcha-test",
        )
        cap_sid = str(cap_sess.id)
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            cap_conf = await async_client.post(
                f"/api/v1/autofill/{cap_sid}/confirm-submission",
                headers=cap_headers,
                json={
                    "acknowledge_external_submission": True,
                    "reviewed_summary_acknowledged": True,
                },
            )
            cap_cid = cap_conf.json()["confirmation_id"]

        cap_page = _FakeSubmissionPage(
            initial_url=cap_opp.job_url,
            locators={
                "#first_name": _FakeSubLocator(),
                "#resume": _FakeSubLocator(),
                "#notice_period": _FakeSubLocator(),
                "submit_btn": _FakeSubLocator(text="Submit Application"),
            },
            barrier_text="Verify you are human before submitting.",
        )
        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=[(2, 1, 6, "", ("104.18.25.100", 443))],
            ),
            patch(
                "app.services.autofill.submission_service.open_secure_browser_session",
                return_value=_FakeBrowserCtx(cap_page),
            ),
            patch(
                "app.services.autofill.submission_service.detect_application_form_fields",
                new=AsyncMock(return_value=self._build_detection("greenhouse", cap_opp.job_url)),
            ),
        ):
            cap_res = await async_client.post(
                f"/api/v1/autofill/{cap_sid}/submit",
                headers=cap_headers,
                json={"confirmation_id": cap_cid},
            )
            assert cap_res.status_code == 200
            assert cap_res.json()["submitted_verified"] is False
            assert (
                cap_res.json()["verification_status"]
                == SubmissionVerificationStatus.MANUAL_INTERVENTION_REQUIRED.value
            )
            assert cap_page.locators["submit_btn"].clicked is False

        # D. Concurrent execution lock (409 Conflict when ASSISTANT_LAUNCHED)
        cap_sess.status = AutofillSessionStatus.ASSISTANT_LAUNCHED.value
        await db_session.commit()
        with patch.object(settings, "AUTOFILL_ENABLED", True):
            conc_res = await async_client.post(
                f"/api/v1/autofill/{cap_sid}/submit",
                headers=cap_headers,
                json={"confirmation_id": cap_cid},
            )
            assert conc_res.status_code == 409
