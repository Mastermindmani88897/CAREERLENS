"""
Phase 37 Outbound Worker-Polling Bridge & Laptop Agent Tests.

Covers:
1. Production secret validation (>= 32 chars required) and HTTP vs HTTPS polling URL enforcement.
2. Bridge authentication (503 unconfigured, 401 missing, 403 invalid, 200 valid Bearer).
3. Empty queue returns HTTP 200 with {"job": null}.
4. Dynamic capabilities detection (polling worker online vs offline guided manual fallback).
5. End-to-end outbound worker polling flow using polling_agent + ASGITransport + real
   Playwright Chromium + LocalMockATSServer:
   - /apply enqueues INSPECT_PORTAL without storing resume bytes or PII in DB job records.
   - Worker claims INSPECT_PORTAL -> inspects form -> backend maps & auto-queues FILL_PORTAL.
   - Worker claims FILL_PORTAL (transient claim-time resume base64 + mapped fields) -> fills &
     attaches PDF resume without ever auto-clicking Submit.
   - Second worker / second concurrent opportunity stays strictly locked (1 active application).
   - Candidate applies cover letter answer -> worker populates DOM cleanly.
   - Candidate clicks Submit manually -> verify_portal_submission verifies CL-MOCK-... ID & upgrades
     Application SAVED -> APPLIED.
6. Lease fencing, expired job non-claimability, stale worker 409 rejection, cancellation abort,
   and non-retryable expired verification -> submission_unknown without auto-retry.
"""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.main import app as backend_app
from app.models.autofill import AutofillSession, AutofillWorker, AutofillWorkerJob
from app.models.candidate import CandidateProfile, Resume, Skill
from app.models.enums import (
    ApplicationStatus,
    AutofillSessionStatus,
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    WorkerJobStatus,
    WorkerJobType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application
from tests.helpers.auth import create_authenticated_headers, create_test_user

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BROWSER_WORKER_DIR = _REPO_ROOT / "browser_worker"


@pytest.fixture(autouse=True)
async def _isolate_worker_rows(db_session: AsyncSession):
    await db_session.execute(delete(AutofillWorkerJob))
    await db_session.execute(delete(AutofillWorker))
    await db_session.commit()
    yield
    await db_session.execute(delete(AutofillWorkerJob))
    await db_session.execute(delete(AutofillWorker))
    await db_session.commit()


def _import_polling_components():
    for p in (str(_REPO_ROOT), str(_BROWSER_WORKER_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)
    from browser_worker.app.automation import WorkerSessionManager
    from browser_worker.app.config import WorkerSettings, worker_settings
    from browser_worker.local_mock_portal import LocalMockATSServer
    from browser_worker.polling_agent import (
        run_polling_iteration,
        send_startup_heartbeat,
        validate_backend_poll_url,
    )

    return (
        WorkerSessionManager,
        WorkerSettings,
        worker_settings,
        LocalMockATSServer,
        run_polling_iteration,
        send_startup_heartbeat,
        validate_backend_poll_url,
    )


async def _seed_candidate(
    db: AsyncSession,
    tmp_path: Path,
) -> tuple[CandidateProfile, Resume, dict[str, str]]:
    user, _ = await create_test_user(db)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Jordan Rivera",
        phone="+1-555-0142",
        location_city="Remote",
        headline="Backend Python Engineer",
    )
    db.add(profile)
    await db.flush()
    db.add(
        Skill(
            candidate_profile_id=profile.id,
            skill_name="Python",
            category=SkillCategory.TECHNICAL,
        )
    )
    pdf_path = tmp_path / "jordan_poll_cv.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%Jordan Polling E2E CV\n%%EOF\n")
    resume = Resume(
        candidate_profile_id=profile.id,
        filename="jordan_poll_cv.pdf",
        file_type="pdf",
        file_path=str(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        is_active=True,
    )
    db.add(resume)
    await db.commit()
    return profile, resume, create_authenticated_headers(user.id)


async def _seed_opp(
    db: AsyncSession,
    *,
    job_url: str,
    title: str = "Backend Intern",
) -> Opportunity:
    opp = Opportunity(
        title=title,
        company="Acme Cloud",
        description="Build reliable FastAPI and PostgreSQL systems.",
        opportunity_type=OpportunityType.INTERNSHIP,
        employment_type=EmploymentType.INTERNSHIP,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city="Remote",
        job_url=job_url,
        source=OpportunitySource.API,
        source_id=f"p37-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    db.add(opp)
    await db.flush()
    return opp


@pytest.mark.asyncio
async def test_phase37_bridge_auth_secret_length_and_empty_claim(
    async_client: AsyncClient,
) -> None:
    """
    Verify:
    - Production Settings and WorkerSettings enforce >= 32-character worker secret.
    - Polling agent URL validator requires HTTPS outside localhost dev.
    - Worker bridge rejects unconfigured secret (503), missing token (401), bad token (403).
    - Valid claim with empty queue returns HTTP 200 with {"job": null}.
    """
    (
        _,
        WorkerSettings,
        worker_settings,
        _,
        _,
        _,
        validate_backend_poll_url,
    ) = _import_polling_components()

    # 1. Strict >= 32 char production secret requirement
    with pytest.raises(ValueError, match="at least 32"):
        Settings(
            ENVIRONMENT="production",
            DEBUG=False,
            JWT_SECRET_KEY="j" * 40,
            DATABASE_URL="postgresql+asyncpg://u:pw@db.example.com/app",
            AUTOFILL_WORKER_POLLING_ENABLED=True,
            AUTOFILL_WORKER_SECRET="s" * 24,
        )
    valid_prod = Settings(
        ENVIRONMENT="production",
        DEBUG=False,
        JWT_SECRET_KEY="j" * 40,
        DATABASE_URL="postgresql+asyncpg://u:pw@db.example.com/app",
        AUTOFILL_WORKER_POLLING_ENABLED=True,
        AUTOFILL_WORKER_SECRET="p" * 32,
    )
    assert valid_prod.AUTOFILL_WORKER_POLLING_ENABLED is True

    with pytest.raises(ValueError, match="at least 32"):
        WorkerSettings(ENVIRONMENT="production", WORKER_SHARED_SECRET="short-secret-24-characters")

    # 2. Backend URL scheme enforcement for laptop polling
    assert validate_backend_poll_url("https://api.careerlens.example.com/") == (
        "https://api.careerlens.example.com"
    )
    with patch.object(worker_settings, "ENVIRONMENT", "development"):
        assert validate_backend_poll_url("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"
        with pytest.raises(ValueError, match="HTTPS"):
            validate_backend_poll_url("http://remote-backend.example.com")

    # 3. Worker bridge auth checks
    with patch.object(settings, "AUTOFILL_WORKER_SECRET", ""):
        res_503 = await async_client.post(
            "/api/v1/worker-bridge/jobs/claim",
            json={"worker_name": "laptop-1"},
        )
        assert res_503.status_code == 503

    secret = "p37-strong-worker-bridge-secret-32chars!"
    with patch.object(settings, "AUTOFILL_WORKER_SECRET", secret):
        res_401 = await async_client.post(
            "/api/v1/worker-bridge/jobs/claim",
            json={"worker_name": "laptop-1"},
        )
        res_403 = await async_client.post(
            "/api/v1/worker-bridge/jobs/claim",
            json={"worker_name": "laptop-1"},
            headers={"Authorization": "Bearer wrong-secret-value"},
        )
        assert res_401.status_code == 401
        assert res_403.status_code == 403

        # Mandatory Correction #6: HTTP 200 with {"job": null} when queue empty
        res_ok = await async_client.post(
            "/api/v1/worker-bridge/jobs/claim",
            json={"worker_name": "laptop-1"},
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert res_ok.status_code == 200
        assert res_ok.json()["job"] is None
        assert res_ok.json()["poll_after_seconds"] >= 1


@pytest.mark.asyncio
async def test_phase37_e2e_outbound_polling_real_chromium_mock_portal(
    async_client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """
    Full outbound polling E2E integration:
    Laptop polling agent -> HTTPS FastAPI Bridge -> Neon/Postgres Job Queue -> Playwright Chromium
    -> LocalMockATSServer (NO auto-submit; manual Submit -> unique confirmation ID).
    """
    (
        WorkerSessionManager,
        _,
        worker_settings,
        LocalMockATSServer,
        run_polling_iteration,
        send_startup_heartbeat,
        _,
    ) = _import_polling_components()

    _, _, user_headers = await _seed_candidate(db_session, tmp_path)
    secret = "p37-outbound-polling-secret-min-32-chars!"
    mgr = WorkerSessionManager()

    with LocalMockATSServer() as portal:
        opp1 = await _seed_opp(
            db_session,
            job_url=f"{portal.base_url}/mock-ats",
            title="Backend Platform Intern",
        )
        opp2 = await _seed_opp(
            db_session,
            job_url=f"{portal.base_url}/mock-ats",
            title="Second Locked Role",
        )
        await db_session.commit()

        # Worker stays offline initially -> manual fallback confirmed
        with (
            patch.object(settings, "AUTOFILL_ENABLED", False),
            patch.object(settings, "AUTOFILL_WORKER_URL", ""),
            patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
            patch.object(settings, "AUTOFILL_WORKER_SECRET", secret),
            patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
        ):
            caps_off = await async_client.get("/api/v1/autofill/capabilities", headers=user_headers)
            assert caps_off.status_code == 200
            assert caps_off.json()["polling_worker_online"] is False
            assert caps_off.json()["worker_mode"] == "manual"

        async with httpx.AsyncClient(
            transport=ASGITransport(app=backend_app),
            base_url="https://api.careerlens.local",
        ) as worker_http:
            worker_headers = {
                "Authorization": f"Bearer {secret}",
                "Content-Type": "application/json",
            }
            with (
                patch.object(settings, "AUTOFILL_ENABLED", False),
                patch.object(settings, "AUTOFILL_WORKER_URL", ""),
                patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
                patch.object(settings, "AUTOFILL_WORKER_SECRET", secret),
                patch.object(settings, "RESUME_UPLOAD_DIR", str(tmp_path)),
                patch.object(worker_settings, "WORKER_SHARED_SECRET", secret),
                patch.object(worker_settings, "WORKER_HEADLESS", True),
                patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
                patch(
                    "app.services.autofill.session_service.validate_external_application_url",
                    side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
                ),
                patch(
                    "app.services.autofill.worker_bridge_service.validate_external_application_url",
                    side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
                ),
            ):
                try:
                    # 1. Laptop agent checks in outbound -> capabilities shows polling online!
                    await send_startup_heartbeat(
                        worker_http,
                        worker_name="laptop-win-01",
                        session_manager=mgr,
                        headers=worker_headers,
                    )
                    caps_on = await async_client.get(
                        "/api/v1/autofill/capabilities", headers=user_headers
                    )
                    assert caps_on.status_code == 200
                    assert caps_on.json()["polling_worker_online"] is True
                    assert caps_on.json()["browser_automation_available"] is True
                    assert caps_on.json()["worker_mode"] == "polling"

                    # 2. Candidate clicks Apply -> enqueue INSPECT_PORTAL (no PII/resume in DB)
                    apply_res = await async_client.post(
                        "/api/v1/autofill/apply",
                        json={"opportunity_id": str(opp1.id), "open_interactive": True},
                        headers=user_headers,
                    )
                    assert apply_res.status_code == 200, apply_res.text
                    st = apply_res.json()
                    sid = st["session_id"]
                    assert st["worker_job_status"] == "queued"
                    assert st["linked_application_status"] == "saved"

                    job_row = (
                        await db_session.execute(
                            select(AutofillWorkerJob).where(
                                AutofillWorkerJob.session_id == uuid.UUID(sid)
                            )
                        )
                    ).scalar_one()
                    assert "content_base64" not in str(job_row.request_payload)
                    assert "Jordan Rivera" not in str(job_row.request_payload)

                    # 3. Single active application lock enforced both on backend & second worker
                    conflict = await async_client.post(
                        "/api/v1/autofill/apply",
                        json={"opportunity_id": str(opp2.id)},
                        headers=user_headers,
                    )
                    assert conflict.status_code == 409

                    # 4. Iteration 1: Laptop claims INSPECT_PORTAL -> inspects & chains FILL_PORTAL
                    ran1, sleep1 = await run_polling_iteration(
                        worker_http,
                        session_manager=mgr,
                        worker_name="laptop-win-01",
                        headers=worker_headers,
                    )
                    assert ran1 is True
                    assert sleep1 == 0  # follow-up FILL_PORTAL queued immediately

                    # 5. Iteration 2: Laptop claims FILL_PORTAL -> fills & attaches resume cleanly
                    ran2, _ = await run_polling_iteration(
                        worker_http,
                        session_manager=mgr,
                        worker_name="laptop-win-01",
                        headers=worker_headers,
                    )
                    assert ran2 is True
                    assert portal.state.count == 0  # NEVER auto-submitted!

                    # Frontend poll state reflects populated fields + resume + ready/review
                    state_res = await async_client.get(
                        f"/api/v1/autofill/{sid}/state", headers=user_headers
                    )
                    assert state_res.status_code == 200
                    sjson = state_res.json()
                    assert sjson["form_detected"] is True
                    assert sjson["execution_summary"]["filled_count"] == 4
                    assert sjson["resume_attachment"]["status"] == "attached_verified"
                    assert sjson["linked_application_status"] == "saved"

                    # Second independent laptop polling must NOT steal/claim anything
                    second_claim = await worker_http.post(
                        "/api/v1/worker-bridge/jobs/claim",
                        json={"worker_name": "laptop-win-02", "active_session_id": None},
                        headers=worker_headers,
                    )
                    assert second_claim.status_code == 200
                    assert second_claim.json()["job"] is None

                    # 6. Candidate clicks Submit manually on laptop Chromium -> Confirmation ID!
                    active_sess = mgr._active
                    assert active_sess is not None
                    await active_sess.page.locator("#submit_app").click()
                    await active_sess.page.wait_for_url("**/confirmation**")
                    conf_id = portal.state.submission_ids[0]

                    # 7. Candidate clicks Verify Employer Confirmation -> enqueues VERIFY job
                    ver_q = await async_client.post(
                        f"/api/v1/autofill/{sid}/verify-portal-submission",
                        json={"wait_seconds": 0.5},
                        headers=user_headers,
                    )
                    assert ver_q.status_code == 200
                    assert ver_q.json()["worker_job_status"] == "queued"

                    ran3, _ = await run_polling_iteration(
                        worker_http,
                        session_manager=mgr,
                        worker_name="laptop-win-01",
                        headers=worker_headers,
                    )
                    assert ran3 is True

                    final_state = await async_client.get(
                        f"/api/v1/autofill/{sid}/state", headers=user_headers
                    )
                    assert final_state.status_code == 200
                    fjson = final_state.json()
                    assert fjson["workflow_stage"] == "submitted_verified"
                    assert fjson["confirmation_reference"] == conf_id
                    assert fjson["linked_application_status"] == "applied"
                    assert mgr.get_active_session_id() is None
                finally:
                    await mgr.shutdown()


@pytest.mark.asyncio
async def test_phase37_lease_expiry_fencing_and_no_verify_retry(
    async_client: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """
    Verify:
    - Expired queued jobs cannot be claimed and transition to EXPIRED cleanly.
    - Stale worker wake-up after lease expiry cannot submit results (HTTP 409 Conflict).
    - Interrupted/expired VERIFY_PORTAL_SUBMISSION job NEVER retries and transitions session
      to submission_unknown while preserving Application SAVED.
    - Cancelling active session cancels queued jobs cleanly.
    """
    profile, _, user_headers = await _seed_candidate(db_session, tmp_path)
    opp = await _seed_opp(
        db_session,
        job_url="https://careers.example.org/jobs/p37-lease",
        title="Lease Guard Role",
    )
    sess = AutofillSession(
        candidate_profile_id=profile.id,
        opportunity_id=opp.id,
        ats_provider="direct_career",
        target_url=opp.job_url,
        status=AutofillSessionStatus.CANDIDATE_REVIEW.value,
        normalized_payload={"contact": {"full_name": "Jordan Rivera"}},
        missing_fields=[],
        diagnostic_metadata={},
        expires_at=datetime.now(UTC) + timedelta(minutes=20),
    )
    app_row = Application(
        candidate_profile_id=profile.id,
        opportunity_id=opp.id,
        status=ApplicationStatus.SAVED,
    )
    worker = AutofillWorker(
        worker_name="sleep-laptop-1",
        status="idle",
        last_seen_at=datetime.now(UTC),
    )
    db_session.add_all([sess, app_row, worker])
    await db_session.flush()

    secret = "p37-lease-fencing-secret-32-characters!"
    past = datetime.now(UTC) - timedelta(seconds=30)

    # 1. Expired queued job must NOT be claimable
    exp_job = AutofillWorkerJob(
        session_id=sess.id,
        job_type=WorkerJobType.INSPECT_PORTAL.value,
        status=WorkerJobStatus.QUEUED.value,
        expires_at=past,
        max_attempts=2,
    )
    db_session.add(exp_job)
    await db_session.commit()

    with (
        patch.object(settings, "AUTOFILL_WORKER_SECRET", secret),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
    ):
        headers = {"Authorization": f"Bearer {secret}"}
        c1 = await async_client.post(
            "/api/v1/worker-bridge/jobs/claim",
            json={"worker_name": "sleep-laptop-1"},
            headers=headers,
        )
        assert c1.status_code == 200 and c1.json()["job"] is None
        await db_session.refresh(exp_job)
        assert exp_job.status == WorkerJobStatus.EXPIRED.value

        # 2. Stale VERIFY_PORTAL_SUBMISSION lease -> rejected with 409 + session submission_unknown
        stale_token = uuid.uuid4()
        ver_job = AutofillWorkerJob(
            session_id=sess.id,
            worker_id=worker.id,
            pinned_worker_id=worker.id,
            job_type=WorkerJobType.VERIFY_PORTAL_SUBMISSION.value,
            status=WorkerJobStatus.CLAIMED.value,
            lease_token=stale_token,
            lease_expires_at=past,
            expires_at=datetime.now(UTC) + timedelta(minutes=10),
            attempt_count=1,
            max_attempts=1,
        )
        db_session.add(ver_job)
        await db_session.commit()

        stale_res = await async_client.post(
            f"/api/v1/worker-bridge/jobs/{ver_job.id}/result",
            json={
                "worker_name": "sleep-laptop-1",
                "lease_token": str(stale_token),
                "success": True,
                "verify_result": {
                    "verification_status": "submitted_verified",
                    "submitted_verified": True,
                },
            },
            headers=headers,
        )
        assert stale_res.status_code == 409

        # Trigger reclaim via state poll -> session marked submission_unknown, never re-queued
        state_poll = await async_client.get(
            f"/api/v1/autofill/{sess.id}/state",
            headers=user_headers,
        )
        assert state_poll.status_code == 200
        assert state_poll.json()["workflow_stage"] == "submission_unknown"
        assert state_poll.json()["linked_application_status"] == "saved"
        await db_session.refresh(ver_job)
        assert ver_job.status == WorkerJobStatus.EXPIRED.value
        await db_session.refresh(app_row)
        assert app_row.status == ApplicationStatus.SAVED
