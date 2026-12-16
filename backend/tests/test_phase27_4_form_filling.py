"""
Phase 27.4 Automated Application Form Filling Tests.

Covers:
- Text, email, tel, url, number, textarea population & verification.
- Select/dropdown, radio group, and checkbox interactions.
- Missing candidate data, uncertain mappings, existing field values, and disabled controls.
- Authorized resume attachment, path-traversal/magic-byte/accept-type rejection.
- Dynamic field disappearance, browser timeout, and zero-submission guardrails.
- API execution endpoints (/execute, /execution, /execution/fields, /execution/summary),
  idempotency, concurrent lock (409), cancellation, and cross-candidate isolation.
"""

from __future__ import annotations

import socket
import uuid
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
    AutofillSessionStatus,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.services.autofill import (
    BrowserPageSnapshot,
    DetectedFormField,
    FieldExecutionStatus,
    FieldLocatorStrategy,
    FieldMappingItem,
    FieldOption,
    FormInspectionError,
    execute_form_fill,
    extract_fields_from_raw_dom,
    resolve_authorized_resume_file,
)
from tests.factories.candidate_factory import CandidateProfileFactory
from tests.helpers.auth import create_authenticated_headers, create_test_user

# =============================================================================
# Fake Playwright Locator / Page Harness for Deterministic Unit Tests
# =============================================================================


class FakeLocator:
    """In-memory Playwright Locator stand-in supporting state & verification checks."""

    def __init__(
        self,
        *,
        value: str = "",
        checked: bool = False,
        disabled: bool = False,
        readonly: bool = False,
        present: bool = True,
        file_name: str = "",
        raise_on_fill: Exception | None = None,
        verify_mismatch: bool = False,
    ) -> None:
        self.value = value
        self.checked = checked
        self.disabled = disabled
        self.readonly = readonly
        self.present = present
        self.file_name = file_name
        self.raise_on_fill = raise_on_fill
        self.verify_mismatch = verify_mismatch
        self._filled = False
        self.clicked = False
        self.uploaded_files: list[str] = []

    @property
    def first(self) -> FakeLocator:
        return self

    async def count(self) -> int:
        return 1 if self.present else 0

    async def wait_for(self, **kwargs: Any) -> None:
        if not self.present:
            raise TimeoutError("Element not visible")

    async def is_disabled(self) -> bool:
        return self.disabled

    async def get_attribute(self, name: str) -> str | None:
        if name == "readonly" and self.readonly:
            return "readonly"
        return None

    async def input_value(self) -> str:
        if self.verify_mismatch and self._filled:
            return "CORRUPTED_VALUE"
        return self.value

    async def fill(self, text: str) -> None:
        if self.raise_on_fill is not None:
            raise self.raise_on_fill
        self._filled = True
        self.value = text

    async def select_option(
        self,
        *,
        value: str | None = None,
        label: str | None = None,
    ) -> None:
        self.value = value if value is not None else (label or "")

    async def check(self) -> None:
        self.checked = True

    async def is_checked(self) -> bool:
        return self.checked

    async def set_checked(self, state: bool) -> None:
        self.checked = state

    async def set_input_files(self, path: str) -> None:
        self.uploaded_files.append(path)
        self.file_name = Path(path).name

    async def evaluate(self, script: str) -> Any:
        return self.file_name

    async def click(self) -> None:
        self.clicked = True


class FakePage:
    """In-memory Playwright Page mapping selectors & labels to FakeLocators."""

    def __init__(self, locators: dict[str, FakeLocator] | None = None) -> None:
        self.locators: dict[str, FakeLocator] = locators or {}

    def locator(self, selector: str) -> FakeLocator:
        return self.locators.get(selector, FakeLocator(present=False))

    def get_by_label(self, label: str, exact: bool = False) -> FakeLocator:
        return self.locators.get(f"label:{label}", FakeLocator(present=False))


def _create_pdf_file(directory: Path, filename: str = "candidate_cv.pdf") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF")
    return path


# =============================================================================
# 1. Resume Attachment Security & Validation Tests
# =============================================================================


class TestAuthorizedResumeResolution:
    """Verify secure resume resolution inside RESUME_UPLOAD_DIR."""

    def test_valid_pdf_resume_resolves_cleanly(self, tmp_path: Path) -> None:
        pdf_path = _create_pdf_file(tmp_path, "valid_resume.pdf")
        profile_id = uuid.uuid4()
        resume = Resume(
            id=uuid.uuid4(),
            candidate_profile_id=profile_id,
            filename="valid_resume.pdf",
            file_path=str(pdf_path),
            file_type="pdf",
            file_size_bytes=pdf_path.stat().st_size,
            is_active=True,
        )

        res, err_status, err_reason = resolve_authorized_resume_file(
            resume,
            expected_profile_id=profile_id,
            accept=".pdf,.docx",
            upload_dir=tmp_path,
        )
        assert res is not None
        assert err_status is None
        assert err_reason is None
        assert res.filename == "valid_resume.pdf"
        assert res.resolved_path == pdf_path.resolve()

    def test_rejects_path_traversal_outside_upload_dir(self, tmp_path: Path) -> None:
        outside_dir = tmp_path / "outside"
        outside_file = _create_pdf_file(outside_dir, "secret.pdf")
        storage_dir = tmp_path / "authorized"
        storage_dir.mkdir()
        profile_id = uuid.uuid4()

        resume = Resume(
            id=uuid.uuid4(),
            candidate_profile_id=profile_id,
            filename="secret.pdf",
            file_path=str(outside_file),
            file_type="pdf",
            is_active=True,
        )

        res, err_status, err_reason = resolve_authorized_resume_file(
            resume,
            expected_profile_id=profile_id,
            upload_dir=storage_dir,
        )
        assert res is None
        assert err_status == FieldExecutionStatus.FAILED.value
        assert "security boundary" in (err_reason or "").lower()
        assert str(outside_file) not in (err_reason or "")

    def test_rejects_cross_candidate_resume_and_invalid_signature(self, tmp_path: Path) -> None:
        bad_pdf = tmp_path / "disguised.pdf"
        bad_pdf.write_bytes(b"MZ_FAKE_EXECUTABLE")
        owner_id = uuid.uuid4()
        other_id = uuid.uuid4()

        resume = Resume(
            id=uuid.uuid4(),
            candidate_profile_id=owner_id,
            filename="disguised.pdf",
            file_path=str(bad_pdf),
            file_type="pdf",
            is_active=True,
        )

        # Wrong owner
        res1, st1, _ = resolve_authorized_resume_file(
            resume,
            expected_profile_id=other_id,
            upload_dir=tmp_path,
        )
        assert res1 is None
        assert st1 == FieldExecutionStatus.FAILED.value

        # Executable signature rejected
        res2, st2, reason2 = resolve_authorized_resume_file(
            resume,
            expected_profile_id=owner_id,
            upload_dir=tmp_path,
        )
        assert res2 is None
        assert st2 == FieldExecutionStatus.FAILED.value
        assert "prohibited" in (reason2 or "").lower()

    def test_rejects_unsupported_txt_when_ats_accepts_pdf_docx(self, tmp_path: Path) -> None:
        txt_file = tmp_path / "resume.txt"
        txt_file.write_text("Plain text resume", encoding="utf-8")
        profile_id = uuid.uuid4()

        resume = Resume(
            id=uuid.uuid4(),
            candidate_profile_id=profile_id,
            filename="resume.txt",
            file_path=str(txt_file),
            file_type="txt",
            is_active=True,
        )

        res, st, reason = resolve_authorized_resume_file(
            resume,
            expected_profile_id=profile_id,
            accept=".pdf,.doc,.docx",
            upload_dir=tmp_path,
        )
        assert res is None
        assert st == FieldExecutionStatus.SKIPPED_UNSUPPORTED.value
        assert "not supported" in (reason or "").lower()


# =============================================================================
# 2. Core Form Filling Engine Tests (All Control Types & Safety Rules)
# =============================================================================


class TestFormFillingEngine:
    """Verify population, skipping, verification, and non-submission guarantees."""

    @pytest.mark.asyncio
    async def test_populates_all_supported_types_and_never_clicks_submit(
        self, tmp_path: Path
    ) -> None:
        pdf_path = _create_pdf_file(tmp_path, "ada_cv.pdf")
        profile_id = uuid.uuid4()
        resume = Resume(
            id=uuid.uuid4(),
            candidate_profile_id=profile_id,
            filename="ada_cv.pdf",
            file_path=str(pdf_path),
            file_type="pdf",
            file_size_bytes=pdf_path.stat().st_size,
            is_active=True,
        )

        fields = [
            DetectedFormField(
                field_key="first_name",
                field_type="text",
                label="First Name",
                accessible_name="First Name",
                id_attr="first_name",
                locator_strategy=FieldLocatorStrategy("label", "First Name", ["#first_name"]),
            ),
            DetectedFormField(
                field_key="email",
                field_type="email",
                label="Email",
                accessible_name="Email",
                id_attr="email",
            ),
            DetectedFormField(
                field_key="phone",
                field_type="tel",
                label="Phone",
                accessible_name="Phone",
                id_attr="phone",
            ),
            DetectedFormField(
                field_key="bio_textarea",
                field_type="textarea",
                label="Work Experience",
                accessible_name="Work Experience",
                id_attr="bio_textarea",
            ),
            DetectedFormField(
                field_key="degree_select",
                field_type="select",
                label="Degree",
                accessible_name="Degree",
                id_attr="degree_select",
                options=[
                    FieldOption(value="", label="Select..."),
                    FieldOption(value="bs", label="Bachelor of Science"),
                ],
            ),
            DetectedFormField(
                field_key="relocate_radio",
                field_type="radio",
                label="Open to relocation?",
                accessible_name="Open to relocation?",
                name_attr="relocate",
                options=[
                    FieldOption(value="yes", label="Yes"),
                    FieldOption(value="no", label="No"),
                ],
            ),
            DetectedFormField(
                field_key="newsletter_cb",
                field_type="checkbox",
                label="Receive job alerts",
                accessible_name="Receive job alerts",
                id_attr="newsletter_cb",
            ),
            DetectedFormField(
                field_key="resume_file",
                field_type="file",
                label="Resume/CV",
                accessible_name="Resume/CV",
                id_attr="resume_file",
                accept=".pdf,.docx",
            ),
            DetectedFormField(
                field_key="submit_btn",
                field_type="submit",
                label="Submit Application",
                accessible_name="Submit Application",
                id_attr="submit_btn",
            ),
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
                "email",
                "Email",
                "email",
                True,
                "contact.email",
                "ada@example.com",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "phone", "Phone", "tel", False, "contact.phone", "+1-555-0199", "high", "mapped"
            ),
            FieldMappingItem(
                "bio_textarea",
                "Work Experience",
                "textarea",
                False,
                "experiences",
                "Principal Engineer at Analytical Engines",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "degree_select",
                "Degree",
                "select",
                False,
                "education.degree",
                "Bachelor of Science",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "relocate_radio",
                "Open to relocation?",
                "radio",
                False,
                "contact.open_to_relocation",
                "Yes",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "newsletter_cb",
                "Receive job alerts",
                "checkbox",
                False,
                "preferences.alerts",
                True,
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "resume_file",
                "Resume/CV",
                "file",
                True,
                "resume.attachment",
                {"filename": "ada_cv.pdf"},
                "high",
                "mapped",
            ),
        ]

        submit_loc = FakeLocator()
        page = FakePage(
            {
                "#first_name": FakeLocator(),
                "#email": FakeLocator(),
                "#phone": FakeLocator(),
                "#bio_textarea": FakeLocator(),
                "#degree_select": FakeLocator(),
                'input[type="radio"][name="relocate"][value="yes"]': FakeLocator(),
                "#newsletter_cb": FakeLocator(),
                "#resume_file": FakeLocator(),
                "#submit_btn": submit_loc,
            }
        )

        exec_res = await execute_form_fill(
            page,
            detected_fields=fields,
            field_mappings=mappings,
            resume=resume,
            candidate_profile_id=profile_id,
            upload_dir=tmp_path,
        )

        assert exec_res.submitted is False
        assert submit_loc.clicked is False
        assert exec_res.total_detected_fields == 9
        assert exec_res.filled_count == 8
        assert exec_res.verified_count == 8
        assert exec_res.skipped_count == 1  # submit control skipped
        assert exec_res.failed_count == 0
        assert exec_res.resume_attachment.status == "attached_verified"
        assert exec_res.resume_attachment.filename == "ada_cv.pdf"
        assert page.locators["#first_name"].value == "Ada"
        assert page.locators["#email"].value == "ada@example.com"
        assert page.locators["#degree_select"].value == "bs"
        assert page.locators['input[type="radio"][name="relocate"][value="yes"]'].checked is True
        assert page.locators["#newsletter_cb"].checked is True

    @pytest.mark.asyncio
    async def test_skips_missing_uncertain_existing_disabled_and_tracks_failures(
        self, tmp_path: Path
    ) -> None:
        fields = [
            DetectedFormField(
                field_key="missing_phone",
                field_type="tel",
                label="Phone",
                accessible_name="Phone",
                id_attr="missing_phone",
            ),
            DetectedFormField(
                field_key="uncertain_website",
                field_type="url",
                label="Website",
                accessible_name="Website",
                id_attr="uncertain_website",
            ),
            DetectedFormField(
                field_key="existing_city",
                field_type="text",
                label="City",
                accessible_name="City",
                id_attr="existing_city",
            ),
            DetectedFormField(
                field_key="disabled_role",
                field_type="text",
                label="Role",
                accessible_name="Role",
                id_attr="disabled_role",
            ),
            DetectedFormField(
                field_key="vanished_field",
                field_type="text",
                label="Full Name",
                accessible_name="Full Name",
                id_attr="vanished_field",
            ),
            DetectedFormField(
                field_key="mismatch_field",
                field_type="text",
                label="Last Name",
                accessible_name="Last Name",
                id_attr="mismatch_field",
            ),
        ]

        mappings = [
            FieldMappingItem(
                "missing_phone", "Phone", "tel", False, "contact.phone", None, "high", "missing"
            ),
            FieldMappingItem(
                "uncertain_website",
                "Website",
                "url",
                False,
                "contact.portfolio_url",
                "https://ada.dev",
                "medium",
                "uncertain",
                requires_review=True,
                reason="Ambiguous link field",
            ),
            FieldMappingItem(
                "existing_city",
                "City",
                "text",
                False,
                "contact.location",
                "London",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "disabled_role",
                "Role",
                "text",
                False,
                "experiences.title",
                "Engineer",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "vanished_field",
                "Full Name",
                "text",
                True,
                "contact.full_name",
                "Ada Lovelace",
                "high",
                "mapped",
            ),
            FieldMappingItem(
                "mismatch_field",
                "Last Name",
                "text",
                True,
                "contact.last_name",
                "Lovelace",
                "high",
                "mapped",
            ),
        ]

        page = FakePage(
            {
                "#uncertain_website": FakeLocator(),
                "#existing_city": FakeLocator(value="New York"),
                "#disabled_role": FakeLocator(disabled=True),
                "#mismatch_field": FakeLocator(verify_mismatch=True),
                # vanished_field absent from DOM
            }
        )

        res = await execute_form_fill(
            page,
            detected_fields=fields,
            field_mappings=mappings,
            resume=None,
            candidate_profile_id=uuid.uuid4(),
            overwrite_existing=False,
            upload_dir=tmp_path,
        )

        by_key = {r.field_key: r for r in res.field_results}
        assert by_key["missing_phone"].status == FieldExecutionStatus.SKIPPED_MISSING_VALUE.value
        assert (
            by_key["uncertain_website"].status
            == FieldExecutionStatus.SKIPPED_UNCERTAIN_MAPPING.value
        )
        assert by_key["existing_city"].status == FieldExecutionStatus.SKIPPED_EXISTING_VALUE.value
        assert page.locators["#existing_city"].value == "New York"
        assert by_key["disabled_role"].status == FieldExecutionStatus.SKIPPED_UNSUPPORTED.value
        assert by_key["vanished_field"].status == FieldExecutionStatus.FAILED.value
        assert by_key["mismatch_field"].status == FieldExecutionStatus.FAILED.value
        assert res.skipped_count == 4
        assert res.failed_count == 2
        assert res.filled_count == 0


# =============================================================================
# 3. API Endpoints, Authorization, Idempotency & Error Handling Tests
# =============================================================================


class TestPhase274ExecutionAPI:
    """Integration tests for /execute, /execution, /execution/fields, /execution/summary."""

    @pytest.mark.asyncio
    async def test_execute_workflow_endpoints_idempotency_and_auth(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
        tmp_path: Path,
    ) -> None:
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        profile = await CandidateProfileFactory.create(
            db_session,
            user_id=user.id,
            full_name="Grace Hopper",
            phone="+1-555-0102",
        )
        pdf_path = _create_pdf_file(tmp_path, "grace_hopper.pdf")
        resume = Resume(
            candidate_profile_id=profile.id,
            filename="grace_hopper.pdf",
            file_path=str(pdf_path),
            file_type="pdf",
            file_size_bytes=pdf_path.stat().st_size,
            is_active=True,
        )
        db_session.add(resume)

        opp = Opportunity(
            title="Compiler Engineer",
            company="Acme Systems",
            description="Systems role",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.GREENHOUSE,
            source_id=f"gh-{uuid.uuid4()}",
            job_url="https://boards.greenhouse.io/acme/jobs/556677",
            is_active=True,
        )
        db_session.add(opp)

        other_user, _ = await create_test_user(db_session)
        other_headers = create_authenticated_headers(other_user.id)
        await db_session.commit()

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.25.100", 443))]
        gh_dom = [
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
                "fieldType": "file",
                "idAttr": "resume",
                "nameAttr": "resume",
                "label": "Resume/CV *",
                "accessibleName": "Resume/CV",
                "required": True,
                "accept": ".pdf,.docx",
            },
        ]
        gh_detection = extract_fields_from_raw_dom(
            gh_dom,
            ats_provider="greenhouse",
            page_url="https://boards.greenhouse.io/acme/jobs/556677",
            page_title="Compiler Engineer - Acme",
        )

        fake_page = FakePage(
            {
                "#first_name": FakeLocator(),
                "#email": FakeLocator(),
                "#resume": FakeLocator(),
            }
        )
        mock_browser = AsyncMock()
        mock_browser.page = fake_page
        mock_browser.navigate = AsyncMock(
            return_value=BrowserPageSnapshot(
                final_url="https://boards.greenhouse.io/acme/jobs/556677",
                page_title="Compiler Engineer - Acme",
                http_status=200,
            )
        )
        mock_cm = AsyncMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_browser)
        mock_cm.__aexit__ = AsyncMock(return_value=None)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=fake_dns,
            ),
            patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=mock_cm,
            ),
            patch(
                "app.services.autofill.session_service.detect_application_form_fields",
                new=AsyncMock(return_value=gh_detection),
            ),
        ):
            prep = await async_client.post(
                "/api/v1/autofill/prepare",
                json={"opportunity_id": str(opp.id)},
                headers=headers,
            )
            session_id = prep.json()["id"]

            # Executing before inspection -> 409 Conflict
            pre_exec = await async_client.post(
                f"/api/v1/autofill/{session_id}/execute",
                headers=headers,
            )
            assert pre_exec.status_code == 409

            # Inspect first
            insp = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert insp.status_code == 200

            # Execute form filling
            exec_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/execute",
                headers=headers,
            )
            assert exec_resp.status_code == 200
            exec_data = exec_resp.json()
            assert exec_data["status"] == AutofillSessionStatus.FIELDS_POPULATED.value
            assert exec_data["submitted"] is False
            assert exec_data["summary"]["filled_count"] == 3
            assert exec_data["summary"]["verified_count"] == 3
            assert exec_data["resume_attachment"]["status"] == "attached_verified"
            assert str(tmp_path) not in exec_resp.text  # Internal path never exposed

            # Idempotent duplicate call without force does not re-launch browser
            nav_count_before = mock_browser.navigate.await_count
            dup_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/execute",
                headers=headers,
            )
            assert dup_resp.status_code == 200
            assert mock_browser.navigate.await_count == nav_count_before

            # GET execution status, fields, and summary endpoints
            get_exec = await async_client.get(
                f"/api/v1/autofill/{session_id}/execution",
                headers=headers,
            )
            assert get_exec.status_code == 200
            assert get_exec.json()["summary"]["verified_count"] == 3

            get_fields = await async_client.get(
                f"/api/v1/autofill/{session_id}/execution/fields",
                headers=headers,
            )
            assert get_fields.status_code == 200
            assert get_fields.json()["total"] == 3

            get_summary = await async_client.get(
                f"/api/v1/autofill/{session_id}/execution/summary",
                headers=headers,
            )
            assert get_summary.status_code == 200
            assert get_summary.json()["submitted"] is False

            # Cross-candidate isolation (404) & unauthenticated (401)
            for method_name, path in (
                ("post", "execute"),
                ("get", "execution"),
                ("get", "execution/fields"),
                ("get", "execution/summary"),
            ):
                caller = getattr(async_client, method_name)
                r_other = await caller(
                    f"/api/v1/autofill/{session_id}/{path}", headers=other_headers
                )
                assert r_other.status_code == 404
                r_unauth = await caller(f"/api/v1/autofill/{session_id}/{path}")
                assert r_unauth.status_code == 401

    @pytest.mark.asyncio
    async def test_execute_handles_concurrent_lock_timeout_and_cancellation(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        await CandidateProfileFactory.create(db_session, user_id=user.id, full_name="Alan Turing")

        opp = Opportunity(
            title="Cryptographer",
            company="LeverLabs",
            description="Security engineering",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.LEVER,
            source_id=f"lever-{uuid.uuid4()}",
            job_url="https://jobs.lever.co/leverlabs/12345678-aaaa-bbbb/apply",
            is_active=True,
        )
        db_session.add(opp)
        await db_session.commit()

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.25.100", 443))]
        lever_detection = extract_fields_from_raw_dom(
            [
                {
                    "tag": "input",
                    "fieldType": "text",
                    "idAttr": "name",
                    "nameAttr": "name",
                    "label": "Full name *",
                    "accessibleName": "Full name",
                    "required": True,
                }
            ],
            ats_provider="lever",
            page_url="https://jobs.lever.co/leverlabs/12345678-aaaa-bbbb/apply",
            page_title="LeverLabs Apply",
        )

        mock_browser = AsyncMock()
        mock_browser.navigate = AsyncMock(
            return_value=BrowserPageSnapshot(
                final_url="https://jobs.lever.co/leverlabs/12345678-aaaa-bbbb/apply",
                page_title="LeverLabs Apply",
                http_status=200,
            )
        )
        mock_cm = AsyncMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_browser)
        mock_cm.__aexit__ = AsyncMock(return_value=None)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=fake_dns,
            ),
            patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=mock_cm,
            ),
            patch(
                "app.services.autofill.session_service.detect_application_form_fields",
                new=AsyncMock(return_value=lever_detection),
            ),
        ):
            prep = await async_client.post(
                "/api/v1/autofill/prepare",
                json={"opportunity_id": str(opp.id)},
                headers=headers,
            )
            session_id = uuid.UUID(prep.json()["id"])

            insp = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert insp.status_code == 200

            # Simulate concurrent in-progress execution lock -> 409 Conflict
            res = await db_session.execute(
                select(AutofillSession).where(AutofillSession.id == session_id)
            )
            db_sess = res.scalar_one()
            db_sess.status = AutofillSessionStatus.ASSISTANT_LAUNCHED.value
            await db_session.commit()

            lock_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/execute",
                headers=headers,
            )
            assert lock_resp.status_code == 409

            # Restore CANDIDATE_REVIEW and simulate browser timeout -> 422
            db_sess.status = AutofillSessionStatus.CANDIDATE_REVIEW.value
            await db_session.commit()

            timeout_browser = AsyncMock()
            timeout_browser.navigate = AsyncMock(
                side_effect=FormInspectionError("Timed out loading external application page.")
            )
            timeout_cm = AsyncMock()
            timeout_cm.__aenter__ = AsyncMock(return_value=timeout_browser)
            timeout_cm.__aexit__ = AsyncMock(return_value=None)

            with patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=timeout_cm,
            ):
                timeout_resp = await async_client.post(
                    f"/api/v1/autofill/{session_id}/execute",
                    headers=headers,
                )
                assert timeout_resp.status_code == 422

            # Cancel session -> subsequent execute returns 409
            cancel_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/cancel",
                headers=headers,
            )
            assert cancel_resp.status_code == 200
            after_cancel = await async_client.post(
                f"/api/v1/autofill/{session_id}/execute",
                headers=headers,
            )
            assert after_cancel.status_code == 409
