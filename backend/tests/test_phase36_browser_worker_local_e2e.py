"""
Phase 36 Browser Worker Local E2E & Failure-Scenario Test Suite.

Reuses LocalMockATSServer (127.0.0.1) and tests real Playwright Chromium against controlled
mock ATS portals covering:
1. Full authenticated workflow: inspect -> field detection -> fill -> resume attach ->
   never auto-submit -> manual Submit click -> unique confirmation ID verification -> cleanup.
2. Failure scenarios:
   - Missing authentication (401)
   - Invalid authentication (403)
   - Invalid portal URL (400: local test disabled, non-HTTPS, private IP)
   - Missing resume & invalid resume file
   - Unsupported form fields (disabled, read-only, sensitive password, missing locator)
   - CAPTCHA & login barriers
   - Submission without genuine confirmation (stays verification_pending, never submitted)
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from browser_worker.app.automation import WorkerSessionManager  # noqa: E402
from browser_worker.app.config import worker_settings  # noqa: E402
from browser_worker.app.main import app as worker_app  # noqa: E402
from browser_worker.local_mock_portal import LocalMockATSServer  # noqa: E402


@pytest.mark.asyncio
async def test_browser_worker_local_mock_e2e_manual_submit_and_unique_confirmation(
    tmp_path: Path,
) -> None:
    """
    Real Playwright Chromium E2E test against LocalMockATSServer:
    - Inspects & fills candidate name, email, phone, skills textarea, and attaches PDF resume.
    - Skips readonly & disabled fields cleanly.
    - Never clicks Submit automatically (mock server submission count stays 0).
    - After simulated manual Submit click, verifies unique Confirmation ID (CL-MOCK-...).
    """
    mgr = WorkerSessionManager()
    secret = "local-e2e-worker-secret-test-999"
    resume_file = tmp_path / "synthetic_cv.pdf"
    resume_file.write_bytes(b"%PDF-1.4\n%Synthetic Resume E2E\n%%EOF\n")
    resume_b64 = base64.b64encode(resume_file.read_bytes()).decode("ascii")

    with (
        LocalMockATSServer() as portal,
        patch.object(worker_settings, "WORKER_SHARED_SECRET", secret),
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
        patch("browser_worker.app.main.worker_session_manager", mgr),
    ):
        headers = {"Authorization": f"Bearer {secret}"}
        target_url = f"{portal.base_url}/mock-ats"
        sid = "e2e-mock-01"
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=worker_app),
                base_url="http://127.0.0.1:8090",
            ) as wc:
                # 1. Inspect portal
                insp_res = await wc.post(
                    f"/worker/v1/sessions/{sid}/inspect",
                    json={
                        "session_id": sid,
                        "target_url": target_url,
                        "portal_provider": "direct_career",
                        "open_interactive": True,
                    },
                    headers=headers,
                )
                assert insp_res.status_code == 200, insp_res.text
                insp = insp_res.json()
                assert insp["form_detected"] is True
                keys = {f["field_key"] for f in insp["detected_fields"]}
                assert {"full_name", "email", "phone", "skills", "resume"}.issubset(keys)

                # 2. Fill detected fields + attach resume (must NEVER click Submit)
                by_key = {f["field_key"]: f for f in insp["detected_fields"]}
                fill_items = [
                    {
                        "field_key": "full_name",
                        "label": by_key["full_name"]["label"],
                        "field_type": "text",
                        "required": True,
                        "value": "Jordan Rivera",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["full_name"]["locator_strategies"],
                    },
                    {
                        "field_key": "email",
                        "label": by_key["email"]["label"],
                        "field_type": "email",
                        "required": True,
                        "value": "jordan.rivera@example.com",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["email"]["locator_strategies"],
                    },
                    {
                        "field_key": "phone",
                        "label": by_key["phone"]["label"],
                        "field_type": "tel",
                        "required": False,
                        "value": "+1-555-0142",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["phone"]["locator_strategies"],
                    },
                    {
                        "field_key": "skills",
                        "label": by_key["skills"]["label"],
                        "field_type": "textarea",
                        "required": False,
                        "value": "Python, FastAPI, Playwright, PostgreSQL",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["skills"]["locator_strategies"],
                    },
                    {
                        "field_key": "portal_track_code",
                        "label": by_key["portal_track_code"]["label"],
                        "field_type": "text",
                        "required": False,
                        "value": "OVERWRITE_ATTEMPT",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["portal_track_code"]["locator_strategies"],
                    },
                    {
                        "field_key": "disabled_referral",
                        "label": by_key["disabled_referral"]["label"],
                        "field_type": "text",
                        "required": False,
                        "value": "SKIP_ME",
                        "candidate_source": "synthetic",
                        "locator_strategies": by_key["disabled_referral"]["locator_strategies"],
                    },
                ]
                fill_res = await wc.post(
                    f"/worker/v1/sessions/{sid}/fill",
                    json={
                        "session_id": sid,
                        "target_url": target_url,
                        "portal_provider": "direct_career",
                        "keep_browser_open": True,
                        "fields": fill_items,
                        "resume": {
                            "filename": "synthetic_cv.pdf",
                            "file_type": "pdf",
                            "content_base64": resume_b64,
                            "field_key": "resume",
                            "locator_strategies": by_key["resume"]["locator_strategies"],
                        },
                    },
                    headers=headers,
                )
                assert fill_res.status_code == 200, fill_res.text
                fdata = fill_res.json()
                assert fdata["filled_count"] == 4
                assert fdata["verified_count"] == 4
                assert fdata["skipped_count"] == 2
                assert fdata["resume_status"] == "attached_verified"

                outcomes = {r["field_key"]: r for r in fdata["field_results"]}
                assert outcomes["portal_track_code"]["status"] == "skipped_unsupported"
                assert outcomes["disabled_referral"]["status"] == "skipped_unsupported"

                # Guarantee zero submissions triggered automatically
                assert portal.state.count == 0
                pre = await wc.post(
                    f"/worker/v1/sessions/{sid}/verify-portal-submission",
                    json={
                        "session_id": sid,
                        "target_url": target_url,
                        "portal_provider": "direct_career",
                        "wait_seconds": 0.1,
                    },
                    headers=headers,
                )
                assert pre.status_code == 200
                assert pre.json()["verification_status"] == "verification_pending"
                assert pre.json()["submitted_verified"] is False

                # 3. Manual Submit click by user/operator
                active_sess = mgr._active
                assert active_sess is not None
                await active_sess.page.locator("#submit_app").click()
                await active_sess.page.wait_for_url("**/confirmation**")
                assert portal.state.count == 1
                expected_id = portal.state.submission_ids[0]
                assert expected_id.startswith("CL-MOCK-")

                # 4. Verify confirmation ID & automatic browser cleanup
                post = await wc.post(
                    f"/worker/v1/sessions/{sid}/verify-portal-submission",
                    json={
                        "session_id": sid,
                        "target_url": target_url,
                        "portal_provider": "direct_career",
                        "wait_seconds": 0.5,
                    },
                    headers=headers,
                )
                assert post.status_code == 200
                pdata = post.json()
                assert pdata["verification_status"] == "submitted_verified"
                assert pdata["submitted_verified"] is True
                assert pdata["confirmation_reference"] == expected_id
                assert pdata["session_closed"] is True
                assert mgr.get_active_session_id() is None
        finally:
            await mgr.shutdown()


@pytest.mark.asyncio
async def test_browser_worker_failure_scenarios() -> None:
    """
    Verify all required failure modes safely without leaking secrets or forging submission:
    - Missing auth (401) and invalid auth (403)
    - Invalid portal URL (400)
    - Missing resume & unsupported resume payload
    - Unsupported form fields (password, unknown selector, disabled/readonly)
    - CAPTCHA and login barriers
    - Submission attempt without genuine confirmation stays verification_pending
    """
    mgr = WorkerSessionManager()
    secret = "local-failure-suite-secret-12345"

    with (
        LocalMockATSServer() as portal,
        patch.object(worker_settings, "WORKER_SHARED_SECRET", secret),
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch("browser_worker.app.main.worker_session_manager", mgr),
    ):
        headers = {"Authorization": f"Bearer {secret}"}
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=worker_app),
                base_url="http://127.0.0.1:8090",
            ) as wc:
                # 1. Missing and invalid auth
                r_401 = await wc.post(
                    "/worker/v1/sessions/f-auth/inspect",
                    json={"session_id": "f-auth", "target_url": f"{portal.base_url}/mock-ats"},
                )
                r_403 = await wc.post(
                    "/worker/v1/sessions/f-auth/inspect",
                    json={"session_id": "f-auth", "target_url": f"{portal.base_url}/mock-ats"},
                    headers={"Authorization": "Bearer invalid-token"},
                )
                assert r_401.status_code == 401
                assert r_403.status_code == 403

                # 2. Invalid portal URL when local test URLs disabled
                with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False):
                    for bad_url in (
                        f"{portal.base_url}/mock-ats",
                        "http://example.com/apply",
                        "https://10.0.0.1/internal",
                    ):
                        bad_res = await wc.post(
                            "/worker/v1/sessions/f-url/inspect",
                            json={"session_id": "f-url", "target_url": bad_url},
                            headers=headers,
                        )
                        assert bad_res.status_code == 400

                with patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True):
                    # 3. Missing resume + unsupported/non-existent fields
                    fill_missing = await wc.post(
                        "/worker/v1/sessions/f-miss/fill",
                        json={
                            "session_id": "f-miss",
                            "target_url": f"{portal.base_url}/mock-ats",
                            "keep_browser_open": False,
                            "fields": [
                                {
                                    "field_key": "secret_pass",
                                    "label": "Password",
                                    "field_type": "password",
                                    "value": "never-fill",
                                    "locator_strategies": [],
                                },
                                {
                                    "field_key": "nonexistent_custom_widget",
                                    "label": "Nonexistent Custom Widget",
                                    "field_type": "text",
                                    "value": "test",
                                    "locator_strategies": [
                                        {"strategy": "css", "value": "#does_not_exist"}
                                    ],
                                },
                            ],
                            "resume": None,
                        },
                        headers=headers,
                    )
                    assert fill_missing.status_code == 200
                    fm_data = fill_missing.json()
                    assert fm_data["resume_status"] == "skipped_missing"
                    assert fm_data["skipped_count"] == 1
                    assert fm_data["failed_count"] == 1

                    # Invalid resume extension rejected gracefully
                    fill_bad_res = await wc.post(
                        "/worker/v1/sessions/f-badres/fill",
                        json={
                            "session_id": "f-badres",
                            "target_url": f"{portal.base_url}/mock-ats",
                            "keep_browser_open": False,
                            "fields": [],
                            "resume": {
                                "filename": "malware.exe",
                                "file_type": "exe",
                                "content_base64": base64.b64encode(b"MZ_FAKE").decode("ascii"),
                            },
                        },
                        headers=headers,
                    )
                    assert fill_bad_res.status_code == 200
                    assert fill_bad_res.json()["resume_status"] == "skipped_unsupported"

                    # 4. CAPTCHA & Login Barriers detected without bypassing
                    for path in ("/captcha", "/login-barrier"):
                        barrier_res = await wc.post(
                            "/worker/v1/sessions/f-bar/inspect",
                            json={
                                "session_id": "f-bar",
                                "target_url": f"{portal.base_url}{path}",
                                "open_interactive": False,
                            },
                            headers=headers,
                        )
                        assert barrier_res.status_code == 200
                        bdata = barrier_res.json()
                        assert bdata["blocked_by_barrier"] is True
                        assert bdata["form_detected"] is False
                        assert bdata["barrier_reason"]

                    # Barrier during verify returns manual_intervention_required
                    cap_insp = await wc.post(
                        "/worker/v1/sessions/f-cap-ver/inspect",
                        json={
                            "session_id": "f-cap-ver",
                            "target_url": f"{portal.base_url}/captcha",
                            "open_interactive": True,
                        },
                        headers=headers,
                    )
                    assert (
                        cap_insp.status_code == 200
                        and cap_insp.json()["blocked_by_barrier"] is True
                    )
                    cap_ver = await wc.post(
                        "/worker/v1/sessions/f-cap-ver/verify-portal-submission",
                        json={
                            "session_id": "f-cap-ver",
                            "target_url": f"{portal.base_url}/captcha",
                            "wait_seconds": 0.1,
                        },
                        headers=headers,
                    )
                    assert cap_ver.status_code == 200
                    assert cap_ver.json()["verification_status"] == "manual_intervention_required"
                    assert cap_ver.json()["submitted_verified"] is False
                    await wc.delete("/worker/v1/sessions/f-cap-ver", headers=headers)

                    # 5. Submit without genuine confirmation stays verification_pending
                    nc_url = f"{portal.base_url}/no-confirmation"
                    nc_insp = await wc.post(
                        "/worker/v1/sessions/f-nc/inspect",
                        json={
                            "session_id": "f-nc",
                            "target_url": nc_url,
                            "open_interactive": True,
                        },
                        headers=headers,
                    )
                    assert nc_insp.status_code == 200
                    assert mgr._active is not None
                    await mgr._active.page.locator("#nc_submit").click()
                    await mgr._active.page.wait_for_load_state("domcontentloaded")

                    nc_ver = await wc.post(
                        "/worker/v1/sessions/f-nc/verify-portal-submission",
                        json={"session_id": "f-nc", "target_url": nc_url, "wait_seconds": 0.1},
                        headers=headers,
                    )
                    assert nc_ver.status_code == 200
                    assert nc_ver.json()["verification_status"] == "verification_pending"
                    assert nc_ver.json()["submitted_verified"] is False
        finally:
            await mgr.shutdown()
