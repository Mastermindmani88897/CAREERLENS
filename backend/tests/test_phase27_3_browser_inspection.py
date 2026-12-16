"""
Phase 27.3 Browser Automation, Form Detection, Candidate Mapping & Preview Tests.

Covers:
1. Browser lifecycle initialization, route interception, SSRF protections & cleanup.
2. CAPTCHA / authentication barrier detection (zero-bypass policy).
3. Greenhouse and Lever form detection across all supported input types.
4. Candidate-to-form mapping (contact, education, graduation year, skills,
   experience, projects, LinkedIn/GitHub/Portfolio, resume attachment, similar labels).
5. Missing required fields & uncertain mappings flagged for review without data invention.
6. End-to-end API endpoints (/inspect, /fields, /mappings, /missing-fields, /preview, /cancel),
   timeouts, invalid pages, expired/cancelled guards, and cross-candidate authorization.
"""

from __future__ import annotations

import socket
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.candidate import Education, Experience, Project, Resume, Skill
from app.models.enums import (
    AutofillSessionStatus,
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    SkillSource,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.services.autofill import (
    AccessRestrictedError,
    BrowserAutomationError,
    BrowserPageSnapshot,
    FormInspectionError,
    InvalidURLError,
    ProhibitedDestinationError,
    SecureBrowserSession,
    UnsupportedProviderError,
    extract_fields_from_raw_dom,
    inspect_barrier_signals,
    map_form_fields_to_candidate,
    validate_browser_request_url,
)
from tests.factories.candidate_factory import CandidateProfileFactory
from tests.helpers.auth import create_authenticated_headers, create_test_user

# =============================================================================
# Helpers for Mocked Playwright Browser Lifecycle
# =============================================================================


def _make_greenhouse_dom() -> list[dict[str, Any]]:
    """Realistic Greenhouse application DOM control list."""
    return [
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "first_name",
            "nameAttr": "job_application[first_name]",
            "label": "First Name *",
            "accessibleName": "First Name",
            "placeholder": "First name",
            "required": True,
            "autocomplete": "given-name",
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "last_name",
            "nameAttr": "job_application[last_name]",
            "label": "Last Name *",
            "accessibleName": "Last Name",
            "placeholder": "Last name",
            "required": True,
            "autocomplete": "family-name",
        },
        {
            "tag": "input",
            "fieldType": "email",
            "idAttr": "email",
            "nameAttr": "job_application[email]",
            "label": "Email *",
            "accessibleName": "Email",
            "required": True,
            "autocomplete": "email",
        },
        {
            "tag": "input",
            "fieldType": "tel",
            "idAttr": "phone",
            "nameAttr": "job_application[phone]",
            "label": "Phone",
            "accessibleName": "Phone",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "file",
            "idAttr": "resume",
            "nameAttr": "job_application[resume]",
            "label": "Resume/CV *",
            "accessibleName": "Resume/CV",
            "required": True,
            "accept": ".pdf,.doc,.docx",
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "school_input",
            "nameAttr": "job_application[educations][0][school_name]",
            "label": "School",
            "accessibleName": "School",
            "required": False,
        },
        {
            "tag": "select",
            "fieldType": "select",
            "idAttr": "degree_select",
            "nameAttr": "job_application[educations][0][degree]",
            "label": "Degree",
            "accessibleName": "Degree",
            "required": False,
            "options": [
                {"value": "", "label": "Select..."},
                {"value": "bs", "label": "Bachelor of Science"},
                {"value": "ms", "label": "Master of Science"},
            ],
        },
        {
            "tag": "input",
            "fieldType": "number",
            "idAttr": "grad_year",
            "nameAttr": "job_application[educations][0][end_date_year]",
            "label": "Graduation Year",
            "accessibleName": "Graduation Year",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "url",
            "idAttr": "linkedin",
            "nameAttr": "job_application[answers_attributes][0][text_value]",
            "label": "LinkedIn Profile",
            "accessibleName": "LinkedIn Profile",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "url",
            "idAttr": "website_1",
            "nameAttr": "job_application[answers_attributes][1][text_value]",
            "label": "Website",
            "accessibleName": "Website",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "url",
            "idAttr": "website_2",
            "nameAttr": "job_application[answers_attributes][2][text_value]",
            "label": "Website",
            "accessibleName": "Website",
            "required": False,
        },
        {
            "tag": "radio",
            "fieldType": "radio",
            "idAttr": "auth_yes",
            "nameAttr": "work_auth",
            "groupLabel": "Are you legally authorized to work in the US? *",
            "label": "Yes",
            "accessibleName": "Yes",
            "optionValue": "yes",
            "optionLabel": "Yes",
            "required": True,
        },
        {
            "tag": "radio",
            "fieldType": "radio",
            "idAttr": "auth_no",
            "nameAttr": "work_auth",
            "groupLabel": "Are you legally authorized to work in the US? *",
            "label": "No",
            "accessibleName": "No",
            "optionValue": "no",
            "optionLabel": "No",
            "required": True,
        },
        {
            "tag": "checkbox",
            "fieldType": "checkbox",
            "idAttr": "ack_terms",
            "nameAttr": "ack_terms",
            "label": "I confirm the above information is accurate *",
            "accessibleName": "I confirm the above information is accurate",
            "required": True,
        },
        {
            "tag": "textarea",
            "fieldType": "textarea",
            "idAttr": "projects_box",
            "nameAttr": "projects_summary",
            "label": "Notable Projects",
            "accessibleName": "Notable Projects",
            "description": "Share up to 3 engineering projects",
            "required": False,
        },
    ]


def _make_lever_dom() -> list[dict[str, Any]]:
    """Realistic Lever direct-apply DOM control list."""
    return [
        {
            "tag": "input",
            "fieldType": "file",
            "idAttr": "resume-upload-input",
            "nameAttr": "resume",
            "label": "Resume/CV *",
            "accessibleName": "Resume/CV",
            "required": True,
            "accept": ".pdf,.doc,.docx",
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "full-name",
            "nameAttr": "name",
            "label": "Full name *",
            "accessibleName": "Full name",
            "required": True,
        },
        {
            "tag": "input",
            "fieldType": "email",
            "idAttr": "email-input",
            "nameAttr": "email",
            "label": "Email *",
            "accessibleName": "Email",
            "required": True,
        },
        {
            "tag": "input",
            "fieldType": "tel",
            "idAttr": "phone-input",
            "nameAttr": "phone",
            "label": "Phone *",
            "accessibleName": "Phone",
            "required": True,
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "location-input",
            "nameAttr": "location",
            "label": "Current location",
            "accessibleName": "Current location",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "org-input",
            "nameAttr": "org",
            "label": "Current company",
            "accessibleName": "Current company",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "url",
            "idAttr": "github-url",
            "nameAttr": "urls[GitHub]",
            "label": "GitHub URL",
            "accessibleName": "GitHub URL",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "url",
            "idAttr": "portfolio-url",
            "nameAttr": "urls[Portfolio]",
            "label": "Portfolio URL",
            "accessibleName": "Portfolio URL",
            "required": False,
        },
        {
            "tag": "input",
            "fieldType": "text",
            "idAttr": "skills-input",
            "nameAttr": "cards[skills]",
            "label": "Technical Skills",
            "accessibleName": "Technical Skills",
            "required": False,
        },
        {
            "tag": "textarea",
            "fieldType": "textarea",
            "idAttr": "work-exp-box",
            "nameAttr": "cards[experience]",
            "label": "Work Experience Summary",
            "accessibleName": "Work Experience Summary",
            "required": False,
        },
    ]


# =============================================================================
# 1. Browser Automation Foundation, SSRF Routing & Barrier Detection
# =============================================================================


class TestBrowserAutomationAndSecurity:
    """Tests for Playwright lifecycle, SSRF request filtering, and zero-bypass barriers."""

    def test_validate_browser_request_url_ssrf_guards(self) -> None:
        """Reject unsafe schemes, direct IPs, non-allowlisted nav, and private DNS answers."""
        # Non-HTTPS schemes blocked
        with pytest.raises(InvalidURLError):
            validate_browser_request_url("http://boards.greenhouse.io/a/jobs/1", is_navigation=True)
        with pytest.raises(InvalidURLError):
            validate_browser_request_url("file:///etc/passwd", is_navigation=False)

        # Direct IP subresource blocked
        with pytest.raises(ProhibitedDestinationError):
            validate_browser_request_url("https://169.254.169.254/latest", is_navigation=False)
        with pytest.raises(ProhibitedDestinationError):
            validate_browser_request_url("https://127.0.0.1/asset.js", is_navigation=False)

        # Navigation to non-allowlisted domain blocked
        with pytest.raises(UnsupportedProviderError):
            validate_browser_request_url(
                "https://evil.example.com/phish",
                is_navigation=True,
                resolve_dns=False,
            )

        # Subresource resolving to private network IP blocked
        private_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.15", 443))]
        with patch(
            "app.services.autofill.browser_manager.resolve_hostname_ips",
            return_value=private_dns,
        ):
            with pytest.raises(ProhibitedDestinationError):
                validate_browser_request_url(
                    "https://cdn.example.com/app.js",
                    is_navigation=False,
                    resolve_dns=True,
                )

        # Public CDN subresource permitted
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.10.1", 443))]
        with patch(
            "app.services.autofill.browser_manager.resolve_hostname_ips",
            return_value=public_dns,
        ):
            validate_browser_request_url(
                "https://cdn.greenhouse.io/app.js",
                is_navigation=False,
                resolve_dns=True,
            )

    def test_barrier_detection_never_bypasses_captcha_or_login(self) -> None:
        """Detect CAPTCHA, Cloudflare, and login walls passively."""
        captcha_res = inspect_barrier_signals(
            page_title="Just a moment...",
            body_text_sample="Please verify you are human to continue.",
            has_captcha_widget=True,
            has_login_password_form=False,
            http_status=200,
        )
        assert captcha_res.blocked is True
        assert captcha_res.captcha_detected is True

        auth_res = inspect_barrier_signals(
            page_title="Candidate Portal",
            body_text_sample="Sign in to apply for this position.",
            has_captcha_widget=False,
            has_login_password_form=True,
            http_status=200,
        )
        assert auth_res.blocked is True
        assert auth_res.auth_required is True

        ok_res = inspect_barrier_signals(
            page_title="Apply - Software Engineer",
            body_text_sample="First Name Last Name Email Resume/CV",
            has_captcha_widget=False,
            has_login_password_form=False,
            http_status=200,
        )
        assert ok_res.blocked is False

    @pytest.mark.asyncio
    async def test_secure_browser_session_lifecycle_and_cleanup(self) -> None:
        """Verify browser, context, page, and Playwright close deterministically even on error."""
        mock_page = AsyncMock()
        mock_page.url = "https://boards.greenhouse.io/acme/jobs/123"
        mock_page.title = AsyncMock(return_value="Apply for Acme")
        mock_page.goto = AsyncMock(return_value=MagicMock(status=200))
        mock_page.evaluate = AsyncMock(
            return_value={
                "bodyText": "Application Form",
                "hasCaptchaWidget": False,
                "hasLoginPasswordForm": False,
            }
        )
        mock_page.set_default_navigation_timeout = MagicMock()
        mock_page.set_default_timeout = MagicMock()

        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=mock_page)

        mock_browser = AsyncMock()
        mock_browser.new_context = AsyncMock(return_value=mock_context)

        mock_pw = MagicMock()
        mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)

        mock_pw_cm = AsyncMock()
        mock_pw_cm.__aenter__ = AsyncMock(return_value=mock_pw)
        mock_pw_cm.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "app.services.autofill.browser_manager._get_async_playwright",
            return_value=lambda: mock_pw_cm,
        ):
            async with SecureBrowserSession(headless=True, timeout_ms=5000, resolve_dns=False) as s:
                snap = await s.navigate("https://boards.greenhouse.io/acme/jobs/123")
                assert snap.page_title == "Apply for Acme"
                assert snap.http_status == 200

            mock_page.close.assert_awaited_once()
            mock_context.close.assert_awaited_once()
            mock_browser.close.assert_awaited_once()
            mock_pw_cm.__aexit__.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_secure_browser_session_timeout_raises_form_inspection_error(self) -> None:
        """Verify Playwright timeouts translate to FormInspectionError and still close browser."""
        mock_page = AsyncMock()
        mock_page.goto = AsyncMock(side_effect=TimeoutError("Page timeout exceeded"))
        mock_page.set_default_navigation_timeout = MagicMock()
        mock_page.set_default_timeout = MagicMock()

        mock_context = AsyncMock()
        mock_context.new_page = AsyncMock(return_value=mock_page)
        mock_browser = AsyncMock()
        mock_browser.new_context = AsyncMock(return_value=mock_context)
        mock_pw = MagicMock()
        mock_pw.chromium.launch = AsyncMock(return_value=mock_browser)
        mock_pw_cm = AsyncMock()
        mock_pw_cm.__aenter__ = AsyncMock(return_value=mock_pw)
        mock_pw_cm.__aexit__ = AsyncMock(return_value=None)

        with patch(
            "app.services.autofill.browser_manager._get_async_playwright",
            return_value=lambda: mock_pw_cm,
        ):
            async with SecureBrowserSession(headless=True, timeout_ms=1000, resolve_dns=False) as s:
                with pytest.raises(FormInspectionError, match="Timed out"):
                    await s.navigate("https://boards.greenhouse.io/acme/jobs/123")

            mock_browser.close.assert_awaited_once()


# =============================================================================
# 2. Form Detection & Candidate Mapping Tests
# =============================================================================


class TestFormDetectionAndMapping:
    """Tests for Greenhouse/Lever form normalization and candidate field mapping."""

    def test_greenhouse_dom_detection_and_candidate_mapping(self) -> None:
        """Detect all control types, group radios, preserve similar labels, and map fields."""
        detection = extract_fields_from_raw_dom(
            _make_greenhouse_dom(),
            ats_provider="greenhouse",
            page_url="https://boards.greenhouse.io/acme/jobs/123",
            page_title="Senior Engineer at Acme",
        )
        assert detection.form_detected is True
        # Two radio buttons grouped into 1 field => 14 distinct fields
        assert len(detection.fields) == 14
        field_types = {f.field_type for f in detection.fields}
        expected_types = {
            "text",
            "email",
            "tel",
            "file",
            "select",
            "number",
            "url",
            "radio",
            "checkbox",
            "textarea",
        }
        assert expected_types <= field_types

        # Verify radio options grouped
        auth_field = next(f for f in detection.fields if f.field_key == "work_auth")
        assert len(auth_field.options) == 2
        assert auth_field.required is True

        # Verify two "Website" fields preserve distinct keys
        website_fields = [f for f in detection.fields if f.label == "Website"]
        assert len(website_fields) == 2
        assert website_fields[0].field_key != website_fields[1].field_key

        payload = {
            "contact": {
                "first_name": "Ada",
                "last_name": "Lovelace",
                "full_name": "Ada Lovelace",
                "email": "ada@example.com",
                "phone": "",  # Intentionally missing (optional on form)
                "location_full": "London, UK",
                "linkedin_url": "https://linkedin.com/in/ada",
                "github_url": "https://github.com/ada",
                "portfolio_url": "https://ada.dev",
            },
            "educations": [
                {
                    "institution": "University of London",
                    "degree": "Bachelor of Science",
                    "graduation_year": 2022,
                }
            ],
            "experiences": [
                {
                    "company": "Analytical Engines",
                    "title": "Principal Engineer",
                    "start_date": "2022-07-01",
                    "is_current": True,
                }
            ],
            "projects": [
                {
                    "title": "Bernoulli Compiler",
                    "project_url": "https://ada.dev/bernoulli",
                }
            ],
            "skills": ["Python", "PostgreSQL"],
            "resume": {
                "resume_id": "res-1",
                "filename": "ada_resume.pdf",
                "file_type": "pdf",
            },
        }

        mapped = map_form_fields_to_candidate(detection.fields, payload)
        assert mapped.total_detected_fields == 14
        by_key = {m.field_key: m for m in mapped.mappings}

        assert by_key["first_name"].mapped_value == "Ada"
        assert by_key["first_name"].mapping_status == "mapped"
        assert by_key["email"].mapped_value == "ada@example.com"
        assert by_key["phone"].mapping_status == "missing"
        assert by_key["resume"].mapped_value["filename"] == "ada_resume.pdf"
        assert by_key["school_input"].mapped_value == "University of London"
        assert by_key["degree_select"].mapped_value == "Bachelor of Science"
        assert by_key["grad_year"].mapped_value == "2022"
        assert by_key["linkedin"].mapped_value == "https://linkedin.com/in/ada"

        # Uncertain mappings: generic Website fields & Projects free-text summary
        assert by_key["website_1"].mapping_status == "uncertain"
        assert by_key["website_2"].mapping_status == "uncertain"
        assert by_key["projects_box"].mapping_status == "uncertain"
        assert mapped.uncertain_count >= 3

        # Screening & confirmation checkboxes are NEVER invented and flagged as missing required
        missing_keys = {m.field_key for m in mapped.missing_required_fields}
        assert "work_auth" in missing_keys
        assert "ack_terms" in missing_keys
        assert by_key["work_auth"].mapped_value is None

    def test_lever_dom_mapping_and_missing_required_fields(self) -> None:
        """Detect Lever fields and flag missing required phone/resume without fabricating."""
        detection = extract_fields_from_raw_dom(
            _make_lever_dom(),
            ats_provider="lever",
            page_url="https://jobs.lever.co/acme/abcde-12345/apply",
            page_title="Lever Apply",
        )
        assert detection.form_detected is True
        assert len(detection.fields) == 10

        incomplete_payload = {
            "contact": {
                "first_name": "Alan",
                "last_name": "Turing",
                "full_name": "Alan Turing",
                "email": "alan@example.com",
                "phone": "",
                "location_city": "Manchester",
                "location_full": "Manchester, UK",
                "github_url": "https://github.com/aturing",
                "portfolio_url": "",
            },
            "educations": [],
            "experiences": [{"company": "Bletchley", "title": "Cryptanalyst"}],
            "projects": [],
            "skills": ["Python", "Cryptography"],
            "resume": None,
        }

        mapped = map_form_fields_to_candidate(detection.fields, incomplete_payload)
        by_key = {m.field_key: m for m in mapped.mappings}
        assert by_key["full_name"].mapped_value == "Alan Turing"
        assert by_key["github_url"].mapped_value == "https://github.com/aturing"
        assert by_key["skills_input"].mapped_value == "Python, Cryptography"
        assert by_key["org_input"].mapped_value == "Bletchley"
        assert by_key["location_input"].mapped_value == "Manchester, UK"

        # Missing required fields (phone & resume) are caught
        missing_keys = {m.field_key for m in mapped.missing_required_fields}
        assert "phone_input" in missing_keys
        assert "resume_upload_input" in missing_keys


# =============================================================================
# 3. API Endpoint Integration Tests (Mocked Browser)
# =============================================================================


class TestPhase273AutofillInspectionAPI:
    """Integration tests for Phase 27.3 /inspect, /fields, /mappings, /missing-fields, /preview."""

    @pytest.mark.asyncio
    async def test_full_inspect_preview_and_authorization_flow(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        """Verify prepare -> inspect -> /fields, /mappings, /missing-fields, /preview -> cancel."""
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        profile = await CandidateProfileFactory.create(
            db_session,
            user_id=user.id,
            full_name="Katherine Johnson",
            phone="+1-555-0101",
            location_city="Hampton",
            location_state="VA",
            location_country="USA",
            linkedin_url="https://linkedin.com/in/kjohnson",
            github_url="https://github.com/kjohnson",
        )
        db_session.add(
            Education(
                candidate_profile_id=profile.id,
                institution="West Virginia State University",
                degree="Bachelor of Science",
                field_of_study="Mathematics",
                education_level=EducationLevel.BACHELOR,
                end_date=date(2020, 5, 15),
            )
        )
        db_session.add(
            Experience(
                candidate_profile_id=profile.id,
                company="NASA Langley",
                title="Research Mathematician",
                start_date=date(2021, 1, 1),
                is_current=True,
            )
        )
        db_session.add(
            Project(
                candidate_profile_id=profile.id,
                title="Orbital Trajectory Solver",
                project_url="https://github.com/kjohnson/orbit",
            )
        )
        db_session.add(
            Skill(
                candidate_profile_id=profile.id,
                skill_name="Python",
                category=SkillCategory.TECHNICAL,
                source=SkillSource.MANUAL,
            )
        )
        db_session.add(
            Resume(
                candidate_profile_id=profile.id,
                filename="kjohnson_cv.pdf",
                file_path="/storage/kjohnson_cv.pdf",
                file_type="pdf",
                file_size_bytes=42000,
                is_active=True,
            )
        )

        opp = Opportunity(
            title="Flight Software Engineer",
            company="Orbital Dynamics",
            description="Mission critical systems",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.GREENHOUSE,
            source_id=f"gh-{uuid.uuid4()}",
            job_url="https://boards.greenhouse.io/orbital/jobs/778899",
            is_active=True,
        )
        db_session.add(opp)

        # Second user to verify cross-candidate isolation
        other_user, _ = await create_test_user(db_session)
        other_headers = create_authenticated_headers(other_user.id)
        await db_session.commit()

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.25.100", 443))]

        mock_browser_session = AsyncMock()
        mock_browser_session.navigate = AsyncMock(
            return_value=BrowserPageSnapshot(
                final_url="https://boards.greenhouse.io/orbital/jobs/778899",
                page_title="Flight Software Engineer - Orbital Dynamics",
                http_status=200,
            )
        )
        mock_cm = AsyncMock()
        mock_cm.__aenter__ = AsyncMock(return_value=mock_browser_session)
        mock_cm.__aexit__ = AsyncMock(return_value=None)

        gh_detection = extract_fields_from_raw_dom(
            _make_greenhouse_dom(),
            ats_provider="greenhouse",
            page_url="https://boards.greenhouse.io/orbital/jobs/778899",
            page_title="Flight Software Engineer - Orbital Dynamics",
        )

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
                new=AsyncMock(return_value=gh_detection),
            ),
        ):
            prep = await async_client.post(
                "/api/v1/autofill/prepare",
                json={"opportunity_id": str(opp.id)},
                headers=headers,
            )
            assert prep.status_code == 201
            session_id = prep.json()["id"]

            # Inspect form
            insp = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert insp.status_code == 200
            preview_data = insp.json()
            assert preview_data["status"] == AutofillSessionStatus.CANDIDATE_REVIEW.value
            assert preview_data["form_detected"] is True
            assert preview_data["summary"]["total_detected_fields"] == 14
            assert preview_data["summary"]["mapped_count"] >= 7
            assert preview_data["summary"]["missing_required_count"] == 2

            # Endpoint: GET /fields
            fields_resp = await async_client.get(
                f"/api/v1/autofill/{session_id}/fields",
                headers=headers,
            )
            assert fields_resp.status_code == 200
            assert fields_resp.json()["total"] == 14

            # Endpoint: GET /mappings
            mappings_resp = await async_client.get(
                f"/api/v1/autofill/{session_id}/mappings",
                headers=headers,
            )
            assert mappings_resp.status_code == 200
            assert mappings_resp.json()["uncertain_count"] >= 3

            # Endpoint: GET /missing-fields
            missing_resp = await async_client.get(
                f"/api/v1/autofill/{session_id}/missing-fields",
                headers=headers,
            )
            assert missing_resp.status_code == 200
            assert missing_resp.json()["total_missing_required"] == 2

            # Endpoint: GET /preview
            prev_resp = await async_client.get(
                f"/api/v1/autofill/{session_id}/preview",
                headers=headers,
            )
            assert prev_resp.status_code == 200
            assert prev_resp.json()["page_title"] == "Flight Software Engineer - Orbital Dynamics"

            # Cross-candidate isolation check
            for path in ("inspect", "fields", "mappings", "missing-fields", "preview"):
                method = async_client.post if path == "inspect" else async_client.get
                forbidden = await method(
                    f"/api/v1/autofill/{session_id}/{path}",
                    headers=other_headers,
                )
                assert forbidden.status_code == 404

            # Unauthenticated check
            unauth = await async_client.post(f"/api/v1/autofill/{session_id}/inspect")
            assert unauth.status_code == 401

            # Cancel session and verify cancelled session cannot be inspected
            cancel_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/cancel",
                headers=headers,
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == AutofillSessionStatus.CANCELLED.value

            reinspect = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert reinspect.status_code == 409

    @pytest.mark.asyncio
    async def test_inspect_handles_captcha_barrier_and_browser_failure(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        """Verify CAPTCHA returns 422 (AWAITING_CANDIDATE_ACTION) and browser error returns 503."""
        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        await CandidateProfileFactory.create(db_session, user_id=user.id, full_name="Grace Hopper")

        opp = Opportunity(
            title="Systems Engineer",
            company="LeverCorp",
            description="Systems role",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.LEVER,
            source_id=f"lever-{uuid.uuid4()}",
            job_url="https://jobs.lever.co/levercorp/11112222-aaaa-bbbb/apply",
            is_active=True,
        )
        db_session.add(opp)
        await db_session.commit()

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.25.100", 443))]

        captcha_cm = AsyncMock()
        captcha_browser = AsyncMock()
        captcha_browser.navigate = AsyncMock(
            side_effect=AccessRestrictedError("CAPTCHA verification gate detected.")
        )
        captcha_cm.__aenter__ = AsyncMock(return_value=captcha_browser)
        captcha_cm.__aexit__ = AsyncMock(return_value=None)

        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=fake_dns,
            ),
        ):
            prep = await async_client.post(
                "/api/v1/autofill/prepare",
                json={"opportunity_id": str(opp.id)},
                headers=headers,
            )
            session_id = prep.json()["id"]

            # 1. CAPTCHA barrier -> 422 and status awaiting_candidate_action
            with patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=captcha_cm,
            ):
                blocked_resp = await async_client.post(
                    f"/api/v1/autofill/{session_id}/inspect",
                    headers=headers,
                )
                assert blocked_resp.status_code == 422
                assert "captcha" in blocked_resp.json()["detail"].lower()

            sess_after_captcha = await async_client.get(
                f"/api/v1/autofill/{session_id}",
                headers=headers,
            )
            assert (
                sess_after_captcha.json()["status"]
                == AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
            )

            # 2. Browser unavailable -> 503 and status failed
            broken_cm = AsyncMock()
            broken_cm.__aenter__ = AsyncMock(
                side_effect=BrowserAutomationError("Chromium binary missing.")
            )
            broken_cm.__aexit__ = AsyncMock(return_value=None)
            with patch(
                "app.services.autofill.session_service.open_secure_browser_session",
                return_value=broken_cm,
            ):
                fail_resp = await async_client.post(
                    f"/api/v1/autofill/{session_id}/inspect",
                    headers=headers,
                )
                assert fail_resp.status_code == 503

            sess_after_fail = await async_client.get(
                f"/api/v1/autofill/{session_id}",
                headers=headers,
            )
            assert sess_after_fail.json()["status"] == AutofillSessionStatus.FAILED.value

    @pytest.mark.asyncio
    async def test_expired_session_cannot_be_inspected(
        self,
        async_client: AsyncClient,
        db_session: AsyncSession,
    ) -> None:
        """Expired autofill session returns HTTP 409 Conflict when inspected."""
        from sqlalchemy import select

        from app.models.autofill import AutofillSession

        user, _ = await create_test_user(db_session)
        headers = create_authenticated_headers(user.id)
        await CandidateProfileFactory.create(db_session, user_id=user.id, full_name="Tim Berners")

        opp = Opportunity(
            title="Web Architect",
            company="W3C Labs",
            description="Open web standards",
            opportunity_type=OpportunityType.JOB,
            employment_type=EmploymentType.FULLTIME,
            work_mode=WorkMode.REMOTE,
            source=OpportunitySource.GREENHOUSE,
            source_id=f"gh-{uuid.uuid4()}",
            job_url="https://boards.greenhouse.io/w3clabs/jobs/424242",
            is_active=True,
        )
        db_session.add(opp)
        await db_session.commit()

        fake_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.18.25.100", 443))]
        with (
            patch.object(settings, "AUTOFILL_ENABLED", True),
            patch(
                "app.services.autofill.url_validator.resolve_hostname_ips",
                return_value=fake_dns,
            ),
        ):
            prep = await async_client.post(
                "/api/v1/autofill/prepare",
                json={"opportunity_id": str(opp.id)},
                headers=headers,
            )
            session_id = uuid.UUID(prep.json()["id"])

            # Expire the session in DB
            res = await db_session.execute(
                select(AutofillSession).where(AutofillSession.id == session_id)
            )
            db_sess = res.scalar_one()
            db_sess.expires_at = datetime.now(UTC) - timedelta(minutes=5)
            await db_session.commit()

            exp_resp = await async_client.post(
                f"/api/v1/autofill/{session_id}/inspect",
                headers=headers,
            )
            assert exp_resp.status_code == 409
            assert "expired" in exp_resp.json()["detail"].lower()
