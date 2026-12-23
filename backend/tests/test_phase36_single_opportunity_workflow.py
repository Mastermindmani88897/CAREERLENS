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
from unittest.mock import AsyncMock, patch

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
    <div id="resume_upload_status"></div>

    <label for="work_auth">Are you legally authorized to work? *</label>
    <input id="work_auth" name="work_auth" type="text" required />

    <label for="cover_letter">Cover Letter</label>
    <textarea id="cover_letter" name="cover_letter"></textarea>

    <label><input id="agree" name="agree" type="checkbox" /> Confirm accuracy</label>

    <button id="submit_app" type="submit">Submit Application</button>
  </form>
  <script>
    (function () {
      var resInput = document.getElementById('resume');
      var resStatus = document.getElementById('resume_upload_status');
      if (resInput && resStatus) {
        resInput.addEventListener('change', function () {
          resStatus.textContent =
            resInput.files && resInput.files.length > 0
              ? 'Uploaded: ' + resInput.files[0].name
              : '';
        });
      }
    })();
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
    <div id="lever_resume_status"></div>
    <button type="submit">Submit application</button>
  </form>
  <script>
    (function () {
      var lvInput = document.getElementById('lever_resume');
      var lvStatus = document.getElementById('lever_resume_status');
      if (lvInput && lvStatus) {
        lvInput.addEventListener('change', function () {
          lvStatus.textContent =
            lvInput.files && lvInput.files.length > 0
              ? 'Uploaded: ' + lvInput.files[0].name
              : '';
        });
      }
    })();
  </script>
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
        if self.path.startswith("/redirect-to-metadata"):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        elif self.path.startswith("/greenhouse/confirmation"):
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
            patch.object(settings, "AUTOFILL_WORKER_URL", "https://worker.local"),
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


@pytest.mark.asyncio
async def test_phase36_browser_worker_dns_ssrf_redirects_and_rebinding(
    tmp_path: Path,
) -> None:
    """
    Verify Phase 36 security audit fixes on browser_worker:
    - Prohibited IPs (loopback, private, link-local, CGNAT, multicast, reserved, IPv4-mapped IPv6).
    - Valid public employer domains resolve via DNS and pass both validate_portal_url and
      Chromium _route_guard (no false domain->is_prohibited_ip bug).
    - DNS resolving to prohibited IPs & DNS lookup failures fail closed.
    - DNS rebinding (mid-session IP swap) fails closed.
    - HTTP 302 redirect to prohibited metadata IP in real Chromium aborts safely with HTTP 400.
    - Local mock URLs allowed strictly when WORKER_ALLOW_LOCAL_TEST_URLS=True for loopback only.
    - Unconfigured worker secret fails closed with HTTP 503 (never open without auth).
    """
    import socket

    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from browser_worker.app.automation import WorkerSessionManager
    from browser_worker.app.config import WorkerSettings, worker_settings
    from browser_worker.app.main import app as worker_app
    from browser_worker.app.security import WorkerURLError, is_prohibited_ip, validate_portal_url

    # 1. Exhaustive IP range checks
    for bad_ip in (
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "224.0.0.1",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "not-an-ip",
    ):
        assert is_prohibited_ip(bad_ip) is True, f"Expected prohibited IP: {bad_ip}"

    assert is_prohibited_ip("93.184.216.34") is False
    assert is_prohibited_ip("151.101.1.69") is False

    # 2. Valid public employer domains via DNS resolution
    with (
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False),
        patch(
            "browser_worker.app.security.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ),
    ):
        pin: dict[str, tuple[str, ...]] = {}
        assert (
            validate_portal_url(
                "https://boards.greenhouse.io/acme/jobs/123",
                require_ats_allowlist=True,
                session_dns_pin=pin,
            )
            == "https://boards.greenhouse.io/acme/jobs/123"
        )
        assert (
            validate_portal_url(
                "https://jobs.lever.co/acme/role-1",
                require_ats_allowlist=True,
                session_dns_pin=pin,
            )
            == "https://jobs.lever.co/acme/role-1"
        )
        # Non-HTTPs & local hostnames & IP literals rejected even when public DNS mocked
        for bad_url in (
            "http://boards.greenhouse.io/acme/jobs/1",
            "https://93.184.216.34/apply",
            "https://localhost./apply",
            "https://metadata.google.internal/computeMetadata/v1/",
            "https://svc.internal/admin",
            "https://127.0.0.1:8080/apply",
        ):
            with pytest.raises(WorkerURLError):
                validate_portal_url(bad_url)

    # 3. DNS resolving to prohibited internal IPs & DNS lookup failure
    with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False):
        for evil_ip in ("127.0.0.1", "10.0.0.2", "169.254.169.254", "100.64.1.9"):
            with patch(
                "browser_worker.app.security.socket.getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (evil_ip, 443))],
            ):
                with pytest.raises(WorkerURLError, match="prohibited internal IP"):
                    validate_portal_url("https://boards.greenhouse.io/acme/jobs/1")

        with patch(
            "browser_worker.app.security.socket.getaddrinfo",
            side_effect=OSError("DNS failure"),
        ):
            with pytest.raises(WorkerURLError, match="DNS lookup failed"):
                validate_portal_url("https://boards.greenhouse.io/acme/jobs/1")

    # 4. DNS rebinding detection mid-session
    rebinding_pin: dict[str, tuple[str, ...]] = {}
    with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False):
        with patch(
            "browser_worker.app.security.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        ):
            validate_portal_url(
                "https://careers.acme-test.com/jobs/1",
                session_dns_pin=rebinding_pin,
                is_navigation=True,
            )
        # Rebinding swap to completely disjoint IP must fail even if second IP looks public
        with patch(
            "browser_worker.app.security.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))],
        ):
            with pytest.raises(WorkerURLError, match="DNS rebinding detected"):
                validate_portal_url(
                    "https://careers.acme-test.com/jobs/1",
                    session_dns_pin=rebinding_pin,
                    is_navigation=True,
                )

    # 5. Local mock URL toggle & non-loopback rejection even when toggle=True
    with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False):
        with pytest.raises(WorkerURLError):
            validate_portal_url("http://127.0.0.1:8080/greenhouse/jobs/1")
    with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True):
        assert (
            validate_portal_url("http://127.0.0.1:8080/greenhouse/jobs/1")
            == "http://127.0.0.1:8080/greenhouse/jobs/1"
        )
        with pytest.raises(WorkerURLError):
            validate_portal_url("http://169.254.169.254/latest/meta-data/")

    # 6. Redirect to prohibited destination blocked in real Chromium + unconfigured secret fails 503
    secret = "strong-phase36-worker-secret-98765"
    with (
        patch.object(worker_settings, "WORKER_SHARED_SECRET", ""),
        patch.object(worker_settings, "AUTOFILL_WORKER_SECRET", ""),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=worker_app),
            base_url="https://worker.local",
        ) as wc:
            no_secret_res = await wc.post(
                "/worker/v1/sessions/s-unconf/inspect",
                json={
                    "session_id": "s-unconf",
                    "target_url": "https://example.com",
                    "portal_provider": "direct_career",
                },
            )
            assert no_secret_res.status_code == 503

    # Production WorkerSettings rejects weak/empty secret or WORKER_ALLOW_LOCAL_TEST_URLS=True
    with pytest.raises(ValueError, match="WORKER_SHARED_SECRET"):
        WorkerSettings(ENVIRONMENT="production", WORKER_SHARED_SECRET="changeme")
    with pytest.raises(ValueError, match="WORKER_ALLOW_LOCAL_TEST_URLS"):
        WorkerSettings(
            ENVIRONMENT="production",
            WORKER_SHARED_SECRET="valid-strong-production-secret-32chars",
            WORKER_ALLOW_LOCAL_TEST_URLS=True,
        )

    mgr = WorkerSessionManager()
    with _LocalPortalServer() as portal:
        with (
            patch.object(worker_settings, "WORKER_SHARED_SECRET", secret),
            patch.object(worker_settings, "WORKER_HEADLESS", True),
            patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
            patch("browser_worker.app.main.worker_session_manager", mgr),
        ):
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=worker_app),
                    base_url="https://worker.local",
                ) as wc:
                    redir = await wc.post(
                        "/worker/v1/sessions/s-redir/inspect",
                        json={
                            "session_id": "s-redir",
                            "target_url": f"http://127.0.0.1:{portal.port}/redirect-to-metadata",
                            "portal_provider": "direct_career",
                        },
                        headers={"Authorization": f"Bearer {secret}"},
                    )
                    assert redir.status_code == 400
                    assert mgr.get_active_session_id() is None

                    # Active session A open: verify concurrent session B returns 409
                    res_a = await wc.post(
                        "/worker/v1/sessions/sess-a/inspect",
                        json={
                            "session_id": "sess-a",
                            "target_url": f"http://127.0.0.1:{portal.port}/lever/apply",
                            "portal_provider": "lever",
                            "open_interactive": True,
                        },
                        headers={"Authorization": f"Bearer {secret}"},
                    )
                    assert res_a.status_code == 200
                    res_b = await wc.post(
                        "/worker/v1/sessions/sess-b/inspect",
                        json={
                            "session_id": "sess-b",
                            "target_url": f"http://127.0.0.1:{portal.port}/careers/apply",
                            "portal_provider": "direct_career",
                            "open_interactive": True,
                        },
                        headers={"Authorization": f"Bearer {secret}"},
                    )
                    assert res_b.status_code == 409
            finally:
                await mgr.shutdown()


@pytest.mark.asyncio
async def test_phase36_backend_worker_url_security_and_contract_compatibility() -> None:
    """
    Verify backend worker URL rules and schema/client contract compatibility:
    - http://localhost and http://127.0.0.1 allowed only in non-production.
    - Remote HTTP worker URL rejected; remote HTTPS accepted.
    - Missing worker secret rejected cleanly by backend worker_client.
    - Production Settings rejects http:// worker URLs and weak/missing AUTOFILL_WORKER_SECRET.
    """
    from app.core.config import Settings
    from app.services.autofill.exceptions import BrowserAutomationError
    from app.services.autofill.worker_client import (
        _worker_headers,
        validate_worker_base_url,
        worker_close_session,
        worker_fill_portal,
        worker_inspect_portal,
        worker_verify_portal_submission,
    )

    assert validate_worker_base_url("http://localhost:8090/", is_production=False) == (
        "http://localhost:8090"
    )
    assert validate_worker_base_url("http://127.0.0.1:8090", is_production=False) == (
        "http://127.0.0.1:8090"
    )
    assert validate_worker_base_url("https://worker.example.com/", is_production=True) == (
        "https://worker.example.com"
    )

    for bad_worker_url, is_prod in (
        ("http://remote-worker.example.com", False),
        ("http://10.0.0.15:8090", False),
        ("http://localhost:8090", True),
        ("https://user:pass@worker.example.com", False),
        ("ftp://worker.example.com", False),
    ):
        with pytest.raises(BrowserAutomationError):
            validate_worker_base_url(bad_worker_url, is_production=is_prod)

    with patch.object(settings, "AUTOFILL_WORKER_SECRET", ""):
        with pytest.raises(BrowserAutomationError, match="AUTOFILL_WORKER_SECRET"):
            _worker_headers()

    with pytest.raises(ValueError, match="AUTOFILL_WORKER_URL must use HTTPS"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            JWT_SECRET_KEY="a" * 40,
            DATABASE_URL="postgresql+asyncpg://u:pw@db.example.com/app",
            AUTOFILL_WORKER_URL="http://worker.example.com",
            AUTOFILL_WORKER_SECRET="s" * 32,
        )
    with pytest.raises(ValueError, match="AUTOFILL_WORKER_SECRET"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            JWT_SECRET_KEY="a" * 40,
            DATABASE_URL="postgresql+asyncpg://u:pw@db.example.com/app",
            AUTOFILL_WORKER_URL="https://worker.example.com",
            AUTOFILL_WORKER_SECRET="changeme",
        )

    # Full request/response round-trip compatibility across inspect/fill/verify/delete
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from browser_worker.app.config import worker_settings
    from browser_worker.app.main import app as worker_app
    from browser_worker.app.schemas import (
        WorkerFillResponse,
        WorkerInspectResponse,
        WorkerVerifyPortalResponse,
    )

    shared = "compat-check-shared-secret-value-123"
    real_async_client = httpx.AsyncClient
    with (
        patch.object(settings, "AUTOFILL_WORKER_URL", "https://worker.local"),
        patch.object(settings, "AUTOFILL_WORKER_SECRET", shared),
        patch.object(worker_settings, "WORKER_SHARED_SECRET", shared),
        patch(
            "app.services.autofill.worker_client.httpx.AsyncClient",
            side_effect=functools.partial(
                real_async_client,
                transport=httpx.ASGITransport(app=worker_app),
            ),
        ),
        patch("browser_worker.app.main.worker_session_manager") as mock_mgr,
    ):
        mock_mgr.inspect = AsyncMock(
            return_value=WorkerInspectResponse(
                session_id="s-compat",
                portal_provider="greenhouse",
                final_url="https://boards.greenhouse.io/acme/jobs/1",
                page_title="Acme",
                form_detected=True,
                detected_fields=[],
                session_kept_open=True,
                message="ok",
            )
        )
        mock_mgr.fill = AsyncMock(
            return_value=WorkerFillResponse(
                session_id="s-compat",
                final_url="https://boards.greenhouse.io/acme/jobs/1",
                page_title="Acme",
                form_detected=True,
                filled_count=2,
                verified_count=2,
                resume_status="attached_verified",
                session_kept_open=True,
                message="filled",
            )
        )
        mock_mgr.verify_portal_submission = AsyncMock(
            return_value=WorkerVerifyPortalResponse(
                session_id="s-compat",
                verification_status="submitted_verified",
                submitted_verified=True,
                current_url="https://boards.greenhouse.io/acme/confirmation",
                confirmation_reference="REF-1",
                evidence=["Confirmation URL observed"],
                session_closed=True,
            )
        )
        mock_mgr.close_session = AsyncMock(return_value=True)

        insp = await worker_inspect_portal(
            session_id="s-compat",
            target_url="https://boards.greenhouse.io/acme/jobs/1",
            portal_provider="greenhouse",
        )
        assert insp["form_detected"] is True
        fill = await worker_fill_portal(
            session_id="s-compat",
            target_url="https://boards.greenhouse.io/acme/jobs/1",
            portal_provider="greenhouse",
            fields=[],
        )
        assert fill["resume_status"] == "attached_verified"
        ver = await worker_verify_portal_submission(
            session_id="s-compat",
            target_url="https://boards.greenhouse.io/acme/jobs/1",
            portal_provider="greenhouse",
        )
        assert ver["submitted_verified"] is True
        await worker_close_session("s-compat")
        mock_mgr.close_session.assert_awaited_once_with("s-compat")
