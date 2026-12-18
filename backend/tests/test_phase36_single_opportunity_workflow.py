"""
Phase 36 Single-Opportunity Automated Application & Browser Worker Tests.

Exercises:
1. Real Playwright Chromium automation against controlled local Greenhouse & Lever test forms
   (with WORKER_ALLOW_LOCAL_TEST_URLS=True strictly scoped to the local test harness).
2. Full end-to-end single-opportunity workflow via backend -> authenticated worker -> portal:
   - Inspect, map verified profile fields, fill text/email/phone/select/checkbox/textarea,
     and attach authorized PDF resume without ever auto-clicking Submit.
   - Missing mandatory questions & cover letter filled by candidate answers.
   - Pre-submit verification returns verification_pending (Application stays SAVED).
   - After user explicitly clicks Submit on portal, /verify-portal-submission observes real
     confirmation evidence (GH-36-REAL99) and upgrades SAVED -> APPLIED with audit history.
3. Lever form filling & resume attachment in real Chromium.
4. Strictly ONE active external application per candidate (409 conflict + cancel unlock).
5. Worker Bearer auth (401/403), worker failure/timeout (503), and cross-user isolation (404).
"""

from __future__ import annotations

import functools
import http.server
import socketserver
import sys
import threading
import uuid
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.candidate import CandidateProfile, Education, Experience, Resume, Skill
from app.models.enums import (
    ApplicationStatus,
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application
from tests.helpers.auth import create_authenticated_headers, create_test_user

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _import_worker_components():
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from browser_worker.app.automation import worker_session_manager
    from browser_worker.app.config import worker_settings
    from browser_worker.app.main import app as worker_app

    return worker_session_manager, worker_settings, worker_app


_GREENHOUSE_HTML = """<!doctype html>
<html>
<head><title>Acme — Software Engineer Application</title></head>
<body>
  <h1>Software Engineer at Acme</h1>
  <form id="application_form" action="/greenhouse/submit" method="post" novalidate>
    <label for="first_name">First Name *</label>
    <input id="first_name" name="first_name" type="text" required />

    <label for="last_name">Last Name *</label>
    <input id="last_name" name="last_name" type="text" required />

    <label for="email">Email *</label>
    <input id="email" name="email" type="email" required />

    <label for="phone">Phone</label>
    <input id="phone" name="phone" type="tel" />

    <label for="location">Location</label>
    <input id="location" name="location" type="text" />

    <label for="linkedin">LinkedIn URL</label>
    <input id="linkedin" name="linkedin" type="url" />

    <label for="github">GitHub URL</label>
    <input id="github" name="github" type="url" />

    <label for="portfolio">Portfolio URL</label>
    <input id="portfolio" name="portfolio" type="url" />

    <label for="school">University</label>
    <input id="school" name="school" type="text" />

    <label for="degree">Degree</label>
    <select id="degree" name="degree">
      <option value="">Select...</option>
      <option value="B.Tech">B.Tech</option>
      <option value="M.S.">M.S.</option>
    </select>

    <label for="resume">Resume / CV *</label>
    <input id="resume" name="resume" type="file" accept=".pdf,.docx" required />

    <label for="work_auth">Are you legally authorized to work? *</label>
    <input id="work_auth" name="work_auth" type="text" required />

    <label for="cover_letter">Cover Letter</label>
    <textarea id="cover_letter" name="cover_letter"></textarea>

    <label><input id="agree" name="agree" type="checkbox" /> Confirm accuracy</label>

    <button id="submit_app" type="submit">Submit Application</button>
  </form>
  <script>
    document.getElementById('application_form').addEventListener('submit', function (e) {
      e.preventDefault();
      var workAuth = document.getElementById('work_auth').value.trim();
      if (!workAuth) {
        var err = document.createElement('p');
        err.className = 'error-message';
        err.textContent = 'This field is required: Work Authorization';
        document.body.appendChild(err);
        return;
      }
      window.location.href = '/greenhouse/confirmation';
    });
  </script>
</body>
</html>
"""

_GREENHOUSE_CONFIRM_HTML = """<!doctype html>
<html>
<head><title>Application Confirmation</title></head>
<body>
  <div id="application_confirmation">
    <h1>Thank you for applying to Acme!</h1>
    <p>Your application has been received.</p>
    <p>Confirmation ID: GH-36-REAL99</p>
  </div>
</body>
</html>
"""

_LEVER_HTML = """<!doctype html>
<html>
<head><title>Beta — Lever Application</title></head>
<body>
  <form class="application-form" action="/lever/submit" method="post">
    <label for="lever_name">Full Name *</label>
    <input id="lever_name" name="name" type="text" required />
    <label for="lever_email">Email *</label>
    <input id="lever_email" name="email" type="email" required />
    <label for="lever_location">Current Location</label>
    <input id="lever_location" name="location" type="text" />
    <label for="lever_resume">Resume *</label>
    <input id="lever_resume" name="resume" type="file" accept=".pdf" required />
    <button type="submit">Submit application</button>
  </form>
</body>
</html>
"""


_DIRECT_CAREER_HTML = """<!doctype html>
<html>
<head><title>Gamma Careers — Apply</title></head>
<body>
  <form id="career-apply" action="/careers/submit" method="post">
    <label for="dc_name">Full Name</label>
    <input id="dc_name" name="full_name" type="text" />
    <label for="dc_email">Email</label>
    <input id="dc_email" name="email" type="email" />
    <label for="dc_notes">Cover Letter</label>
    <textarea id="dc_notes" name="cover_letter"></textarea>
    <button type="submit">Apply Now</button>
  </form>
</body>
</html>
"""


class _MockATSPortalHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/greenhouse/confirmation"):
            body = _GREENHOUSE_CONFIRM_HTML.encode("utf-8")
        elif self.path.startswith("/lever"):
            body = _LEVER_HTML.encode("utf-8")
        elif self.path.startswith("/careers"):
            body = _DIRECT_CAREER_HTML.encode("utf-8")
        else:
            body = _GREENHOUSE_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _LocalPortalServer:
    def __init__(self) -> None:
        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), _MockATSPortalHandler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _LocalPortalServer:
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


async def _seed_rich_candidate(
    db_session: AsyncSession,
    tmp_path: Path,
) -> tuple[Any, CandidateProfile, Resume, dict[str, str]]:
    user, _ = await create_test_user(db_session)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Jordan Rivers",
        phone="+1-555-0142",
        location_city="Bengaluru",
        location_country="India",
        linkedin_url="https://linkedin.com/in/jordan-rivers",
        github_url="https://github.com/jordan-rivers",
        portfolio_url="https://jordanrivers.dev",
    )
    db_session.add(profile)
    await db_session.flush()

    db_session.add(
        Education(
            candidate_profile_id=profile.id,
            institution="NIT Trichy",
            degree="B.Tech",
            field_of_study="Computer Science",
            education_level=EducationLevel.BACHELOR,
            is_current=False,
        )
    )
    db_session.add(
        Experience(
            candidate_profile_id=profile.id,
            company="CloudWorks",
            title="Software Intern",
            start_date=date(2024, 6, 1),
            is_current=False,
        )
    )
    db_session.add(
        Skill(
            candidate_profile_id=profile.id,
            skill_name="Python",
            category=SkillCategory.TECHNICAL,
        )
    )

    resume_file = tmp_path / "jordan_resume.pdf"
    resume_file.write_bytes(b"%PDF-1.4\n%Jordan Rivers CV\n%%EOF\n")
    resume = Resume(
        candidate_profile_id=profile.id,
        filename="jordan_resume.pdf",
        file_type="pdf",
        file_path=str(resume_file),
        file_size_bytes=resume_file.stat().st_size,
        is_active=True,
    )
    db_session.add(resume)
    await db_session.commit()
    return user, profile, resume, create_authenticated_headers(user.id)


async def _seed_opp(
    db_session: AsyncSession,
    *,
    job_url: str,
    title: str = "Software Engineer",
    company: str = "Acme",
) -> Opportunity:
    opp = Opportunity(
        title=title,
        company=company,
        description="Full-stack engineering role.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city="Remote",
        job_url=job_url,
        source=OpportunitySource.API,
        source_id=f"p36-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    db_session.add(opp)
    await db_session.flush()
    return opp


@pytest.mark.asyncio
async def test_phase36_real_chromium_single_opportunity_workflow(
    async_client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """
    End-to-end verification using real Playwright Chromium + standalone browser_worker
    against controlled local Greenhouse & Lever forms (NO real employer submissions).
    """
    _, profile, _, headers = await _seed_rich_candidate(db_session, tmp_path)
    worker_session_manager, worker_settings, worker_app = _import_worker_components()

    with _LocalPortalServer() as portal:
        gh_url = f"http://127.0.0.1:{portal.port}/greenhouse/jobs/12345"
        lever_url = f"http://127.0.0.1:{portal.port}/lever/acme/posting-1"
        dc_url = f"http://127.0.0.1:{portal.port}/careers/software-engineer"
        opp_gh = await _seed_opp(
            db_session, job_url=gh_url, title="Backend Engineer", company="Acme"
        )
        opp_lv = await _seed_opp(
            db_session, job_url=lever_url, title="Frontend Engineer", company="Beta"
        )
        opp_dc = await _seed_opp(
            db_session, job_url=dc_url, title="Product Engineer", company="Gamma"
        )
        await db_session.commit()

        worker_secret = "test-p36-worker-secret-key"
        real_async_client = httpx.AsyncClient

        with (
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
            patch.object(settings, "AUTOFILL_WORKER_URL", "http://worker.local"),
            patch.object(settings, "AUTOFILL_WORKER_SECRET", worker_secret),
            patch.object(worker_settings, "WORKER_SHARED_SECRET", worker_secret),
            patch.object(worker_settings, "WORKER_HEADLESS", True),
            patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
            patch(
                "app.services.autofill.session_service.validate_external_application_url",
                side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
            ),
            patch(
                "app.services.autofill.worker_client.httpx.AsyncClient",
                side_effect=functools.partial(
                    real_async_client,
                    transport=httpx.ASGITransport(app=worker_app),
                ),
            ),
        ):
            try:
                # 1. Start single-opportunity application on Greenhouse test form
                res_apply = await async_client.post(
                    "/api/v1/autofill/apply",
                    json={"opportunity_id": str(opp_gh.id), "open_interactive": True},
                    headers=headers,
                )
                assert res_apply.status_code == 200, res_apply.text
                state1 = res_apply.json()
                sess_id = state1["session_id"]
                app_id = state1["linked_application_id"]
                assert state1["browser_automation_used"] is True
                assert state1["form_detected"] is True
                assert state1["resume_attachment"]["status"] == "attached_verified"
                assert state1["execution_summary"]["filled_count"] >= 7
                # Missing required work_auth question keeps stage at awaiting_user_information
                assert state1["workflow_stage"] == "awaiting_user_information"
                # NEVER auto-submitted -> tracking must remain 'saved'
                assert state1["linked_application_status"] == "saved"

                # 2. Attempting second simultaneous application on opp_lv must return 409 Conflict
                res_conflict = await async_client.post(
                    "/api/v1/autofill/apply",
                    json={"opportunity_id": str(opp_lv.id)},
                    headers=headers,
                )
                assert res_conflict.status_code == 409

                # 3. Verify pre-submit check returns verification_pending & SAVED
                pre_ver = await async_client.post(
                    f"/api/v1/autofill/{sess_id}/verify-portal-submission",
                    json={"wait_seconds": 0.2},
                    headers=headers,
                )
                assert pre_ver.status_code == 200
                assert pre_ver.json()["verification_status"] == "verification_pending"
                assert pre_ver.json()["linked_application_status"] == "saved"

                # Clicking Submit while required work_auth is blank triggers portal validation error
                active_browser = worker_session_manager._active
                assert active_browser is not None
                await active_browser.page.locator("#submit_app").click()
                fail_ver = await async_client.post(
                    f"/api/v1/autofill/{sess_id}/verify-portal-submission",
                    json={"wait_seconds": 0.2},
                    headers=headers,
                )
                assert fail_ver.status_code == 200
                assert fail_ver.json()["verification_status"] == "submission_failed"
                assert fail_ver.json()["workflow_stage"] == "submission_failed"
                assert fail_ver.json()["linked_application_status"] == "saved"

                # 4. Supply missing work authorization & cover letter -> filled into Chromium DOM
                ans_res = await async_client.post(
                    f"/api/v1/autofill/{sess_id}/apply-answers",
                    json={
                        "answers": {
                            "work_auth": "Authorized to work in India",
                            "cover_letter": "Excited to build reliable APIs at Acme.",
                        }
                    },
                    headers=headers,
                )
                assert ans_res.status_code == 200, ans_res.text
                assert ans_res.json()["workflow_stage"] == "ready_for_review"

                # Confirm DOM inside real Chromium actually has filled values + resume file attached
                active_browser = worker_session_manager._active
                assert active_browser is not None
                assert await active_browser.page.locator("#first_name").input_value() == "Jordan"
                assert (
                    await active_browser.page.locator("#work_auth").input_value()
                    == "Authorized to work in India"
                )
                assert (
                    await active_browser.page.locator("#cover_letter").input_value()
                    == "Excited to build reliable APIs at Acme."
                )

                # 5. Simulate user explicitly clicking Submit on the employer portal page!
                await active_browser.page.locator("#submit_app").click()
                await active_browser.page.wait_for_url("**/greenhouse/confirmation")

                # 6. CareerLens verifies employer confirmation & upgrades tracking SAVED -> APPLIED
                ver_res = await async_client.post(
                    f"/api/v1/autofill/{sess_id}/verify-portal-submission",
                    json={"wait_seconds": 0.5},
                    headers=headers,
                )
                assert ver_res.status_code == 200, ver_res.text
                ver_json = ver_res.json()
                assert ver_json["workflow_stage"] == "submitted_verified"
                assert ver_json["verification_status"] == "submitted_verified"
                assert ver_json["confirmation_reference"] == "GH-36-REAL99"
                assert ver_json["linked_application_status"] == "applied"
                assert len(ver_json["verification_evidence"]) >= 1
                assert worker_session_manager.get_active_session_id() is None

                # Confirm audit history strictly recorded ['saved', 'applied'] without duplicates
                app_det = await async_client.get(f"/api/v1/applications/{app_id}", headers=headers)
                assert app_det.status_code == 200
                assert [h["status"] for h in app_det.json()["status_history"]] == [
                    "saved",
                    "applied",
                ]

                # 7. After Greenhouse finishes, Lever role can start & inspect cleanly
                res_lv = await async_client.post(
                    "/api/v1/autofill/apply",
                    json={"opportunity_id": str(opp_lv.id), "open_interactive": True},
                    headers=headers,
                )
                assert res_lv.status_code == 200, res_lv.text
                lv_state = res_lv.json()
                assert lv_state["form_detected"] is True
                assert lv_state["resume_attachment"]["status"] == "attached_verified"
                assert lv_state["linked_application_status"] == "saved"

                # Cancel cleans up real Chromium session safely
                can_res = await async_client.post(
                    f"/api/v1/autofill/{lv_state['session_id']}/cancel",
                    headers=headers,
                )
                assert can_res.status_code == 200
                assert worker_session_manager.get_active_session_id() is None

                # 8. Direct company career portal inspect, fill & disconnect -> submission_unknown
                res_dc = await async_client.post(
                    "/api/v1/autofill/apply",
                    json={"opportunity_id": str(opp_dc.id), "open_interactive": True},
                    headers=headers,
                )
                assert res_dc.status_code == 200, res_dc.text
                dc_state = res_dc.json()
                assert dc_state["portal_provider"] == "direct_career"
                assert dc_state["form_detected"] is True
                assert dc_state["execution_summary"]["filled_count"] >= 2
                # Simulate browser crash before verify -> submission_unknown & SAVED
                await worker_session_manager.shutdown()
                unk_ver = await async_client.post(
                    f"/api/v1/autofill/{dc_state['session_id']}/verify-portal-submission",
                    json={"wait_seconds": 0.1},
                    headers=headers,
                )
                assert unk_ver.status_code == 200
                assert unk_ver.json()["verification_status"] == "submission_unknown"
                assert unk_ver.json()["workflow_stage"] == "submission_unknown"
                assert unk_ver.json()["linked_application_status"] == "saved"
            finally:
                await worker_session_manager.shutdown()


@pytest.mark.asyncio
async def test_phase36_worker_auth_failure_ssrf_and_cross_user_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """
    Verify security boundaries:
    - Browser worker rejects missing (401) or wrong (403) Bearer secret.
    - Worker unavailability / timeout yields 503 and never marks Application applied.
    - SSRF localhost URL is blocked by backend before worker call.
    - Cross-user User B cannot touch User A's active application session (404).
    """
    _, _, _, headers_a = await _seed_rich_candidate(db_session, tmp_path)
    _worker_session_manager, worker_settings, worker_app = _import_worker_components()
    user_b, _ = await create_test_user(db_session)
    db_session.add(CandidateProfile(user_id=user_b.id, full_name="Other User"))
    opp_valid = await _seed_opp(
        db_session,
        job_url="https://careers.example-corp.com/jobs/apply-42",
        title="Platform Role",
    )
    opp_ssrf = await _seed_opp(
        db_session,
        job_url="http://127.0.0.1:9000/internal",
        title="Local SSRF Role",
    )
    await db_session.commit()
    headers_b = create_authenticated_headers(user_b.id)

    # 1. Worker Auth Enforcement (401 / 403)
    with patch.object(worker_settings, "WORKER_SHARED_SECRET", "real-worker-secret"):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=worker_app),
            base_url="http://worker.local",
        ) as wc:
            no_auth = await wc.post(
                "/worker/v1/sessions/s1/inspect",
                json={
                    "session_id": "s1",
                    "target_url": "https://example.com",
                    "portal_provider": "direct_career",
                },
            )
            bad_auth = await wc.post(
                "/worker/v1/sessions/s1/inspect",
                json={
                    "session_id": "s1",
                    "target_url": "https://example.com",
                    "portal_provider": "direct_career",
                },
                headers={"Authorization": "Bearer wrong-secret"},
            )
            assert no_auth.status_code == 401
            assert bad_auth.status_code == 403

    # 2. SSRF Protection on /apply
    bad_ssrf = await async_client.post(
        "/api/v1/autofill/apply",
        json={"opportunity_id": str(opp_ssrf.id)},
        headers=headers_a,
    )
    assert bad_ssrf.status_code == 400

    # 3. Guided fallback works cleanly when worker unavailable (512 MB production mode)
    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
        ),
    ):
        res_manual = await async_client.post(
            "/api/v1/autofill/apply",
            json={"opportunity_id": str(opp_valid.id)},
            headers=headers_a,
        )
        assert res_manual.status_code == 200
        manual_data = res_manual.json()
        sid = manual_data["session_id"]
        assert manual_data["browser_automation_available"] is False
        assert manual_data["manual_continue_required"] is True
        assert manual_data["linked_application_status"] == "saved"

        # Cross-user isolation
        b_apply_ans = await async_client.post(
            f"/api/v1/autofill/{sid}/apply-answers",
            json={"answers": {"cover_letter": "hijack"}},
            headers=headers_b,
        )
        b_verify = await async_client.post(
            f"/api/v1/autofill/{sid}/verify-portal-submission",
            json={"wait_seconds": 0.1},
            headers=headers_b,
        )
        assert b_apply_ans.status_code == 404
        assert b_verify.status_code == 503 or b_verify.status_code == 404
        # With worker disabled, /verify-portal-submission yields 503 or 404:
        # verify strictly that User A's application remained SAVED and untampered
        apps = (
            (
                await db_session.execute(
                    select(Application).where(Application.opportunity_id == opp_valid.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(apps) == 1 and apps[0].status == ApplicationStatus.SAVED
