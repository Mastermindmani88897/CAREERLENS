"""
Phase 37 Polling-Worker Compatibility Tests.

Verifies that:
1. prepare_autofill_session() allows preparation when AUTOFILL_ENABLED=False and either
   a direct browser worker is configured or an outbound polling worker is online.
2. prepare_autofill_session() stays disabled (503) when AUTOFILL_ENABLED=False and no
   direct or online polling worker is available (including stale/offline heartbeats).
3. start_single_opportunity_application() prioritizes the outbound polling worker over
   in-process Playwright even when Playwright is installed and AUTOFILL_ENABLED=True.
4. _run_local_playwright_inspect_and_fill() is NEVER invoked when a polling worker is online.
5. Offline polling worker falls back safely to guided manual preparation without launching
   Chromium, and never automatically submits any application.
6. Legacy in-process browser endpoints (/inspect, /execute, /confirm-submission) remain
   disabled when AUTOFILL_ENABLED=False even if a polling worker is online.
7. Single-active-application locking remains strictly enforced across polling sessions.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.autofill import AutofillWorker, AutofillWorkerJob
from app.models.candidate import CandidateProfile, Skill
from app.models.enums import (
    ApplicationStatus,
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    WorkerJobStatus,
    WorkerJobType,
    WorkerStatus,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application
from tests.helpers.auth import create_authenticated_headers, create_test_user


@pytest.fixture(autouse=True)
async def _isolate_workers(db_session: AsyncSession):
    await db_session.execute(delete(AutofillWorkerJob))
    await db_session.execute(delete(AutofillWorker))
    await db_session.commit()
    yield
    await db_session.execute(delete(AutofillWorkerJob))
    await db_session.execute(delete(AutofillWorker))
    await db_session.commit()


async def _seed_user_profile_and_opp(
    db: AsyncSession,
    *,
    company: str = "Acme Cloud",
    title: str = "Backend Engineer",
    slug: str = "123456",
) -> tuple[CandidateProfile, Opportunity, dict[str, str]]:
    user, _ = await create_test_user(db)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Alex Tester",
        phone="+1-555-0199",
        location_city="Bengaluru",
        headline="Python Backend Developer",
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
    opp = Opportunity(
        title=title,
        company=company,
        description="Build reliable FastAPI backend systems.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city="Bengaluru",
        job_url=f"https://boards.greenhouse.io/acme/jobs/{slug}",
        source=OpportunitySource.API,
        source_id=f"gh-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db.add(opp)
    await db.commit()
    await db.refresh(profile)
    await db.refresh(opp)
    headers = create_authenticated_headers(user.id)
    return profile, opp, headers


async def _register_worker(
    db: AsyncSession,
    *,
    worker_name: str = "windows-laptop-1",
    last_seen_at: datetime | None = None,
    status: WorkerStatus = WorkerStatus.IDLE,
) -> AutofillWorker:
    worker = AutofillWorker(
        worker_name=worker_name,
        status=status.value,
        last_seen_at=last_seen_at or datetime.now(UTC),
    )
    db.add(worker)
    await db.commit()
    await db.refresh(worker)
    return worker


@pytest.mark.asyncio
async def test_prepare_succeeds_with_autofill_disabled_when_polling_worker_online(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, opp, headers = await _seed_user_profile_and_opp(db_session)
    await _register_worker(db_session, worker_name="windows-laptop-1")

    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            return_value=(opp.job_url, ["203.0.113.10"]),
        ),
    ):
        resp = await async_client.post(
            "/api/v1/autofill/prepare",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )

    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["opportunity_id"] == str(opp.id)
    assert data["ats_provider"] == "greenhouse"


@pytest.mark.asyncio
async def test_prepare_stays_disabled_when_no_worker_or_stale_heartbeat(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, opp, headers = await _seed_user_profile_and_opp(db_session)

    # Case 1: Polling disabled, no direct worker
    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", False),
    ):
        resp = await async_client.post(
            "/api/v1/autofill/prepare",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )
    assert resp.status_code == 503
    assert "disabled in system settings" in resp.json()["detail"].lower()

    # Case 2: Polling enabled, but worker heartbeat is stale (offline)
    stale_ts = datetime.now(UTC) - timedelta(
        seconds=settings.AUTOFILL_WORKER_HEARTBEAT_TTL_SECONDS + 30
    )
    await _register_worker(db_session, worker_name="stale-laptop-1", last_seen_at=stale_ts)

    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
    ):
        resp_stale = await async_client.post(
            "/api/v1/autofill/prepare",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )
    assert resp_stale.status_code == 503
    assert "disabled in system settings" in resp_stale.json()["detail"].lower()


@pytest.mark.asyncio
async def test_prepare_succeeds_with_autofill_disabled_when_direct_worker_configured(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, opp, headers = await _seed_user_profile_and_opp(db_session)

    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", "https://worker.example.com"),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", False),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            return_value=(opp.job_url, ["203.0.113.10"]),
        ),
    ):
        resp = await async_client.post(
            "/api/v1/autofill/prepare",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )

    assert resp.status_code == 201, resp.text
    assert resp.json()["opportunity_id"] == str(opp.id)


@pytest.mark.asyncio
async def test_apply_prioritizes_polling_worker_over_in_process_playwright(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    profile, opp, headers = await _seed_user_profile_and_opp(db_session)
    await _register_worker(db_session, worker_name="windows-laptop-1")

    mock_local_pw = AsyncMock()
    with (
        patch.object(settings, "AUTOFILL_ENABLED", True),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
        patch("app.services.autofill.session_service.find_spec", return_value=object()),
        patch(
            "app.services.autofill.session_service._run_local_playwright_inspect_and_fill",
            mock_local_pw,
        ),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            return_value=(opp.job_url, ["203.0.113.10"]),
        ),
    ):
        resp = await async_client.post(
            "/api/v1/autofill/apply",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )

    assert resp.status_code == 200, resp.text
    mock_local_pw.assert_not_awaited()

    body = resp.json()
    assert body["linked_application_status"] == ApplicationStatus.SAVED.value
    assert body["worker_job_id"] is not None
    assert body["worker_job_status"] == WorkerJobStatus.QUEUED.value

    jobs = (await db_session.execute(select(AutofillWorkerJob))).scalars().all()
    assert len(jobs) == 1
    assert jobs[0].job_type == WorkerJobType.INSPECT_PORTAL.value

    app_row = (
        await db_session.execute(
            select(Application).where(
                Application.candidate_profile_id == profile.id,
                Application.opportunity_id == opp.id,
            )
        )
    ).scalar_one()
    assert app_row.status == ApplicationStatus.SAVED


@pytest.mark.asyncio
async def test_apply_handles_offline_polling_worker_without_launching_chromium(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    profile, opp, headers = await _seed_user_profile_and_opp(db_session)
    stale_ts = datetime.now(UTC) - timedelta(
        seconds=settings.AUTOFILL_WORKER_HEARTBEAT_TTL_SECONDS + 60
    )
    await _register_worker(db_session, worker_name="offline-laptop-1", last_seen_at=stale_ts)

    mock_local_pw = AsyncMock()
    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
        patch(
            "app.services.autofill.session_service._run_local_playwright_inspect_and_fill",
            mock_local_pw,
        ),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            return_value=(opp.job_url, ["203.0.113.10"]),
        ),
    ):
        resp = await async_client.post(
            "/api/v1/autofill/apply",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )

    assert resp.status_code == 200, resp.text
    mock_local_pw.assert_not_awaited()
    body = resp.json()
    assert body["worker_job_id"] is None
    assert body["worker_job_status"] is None
    assert body["linked_application_status"] == ApplicationStatus.SAVED.value

    jobs = (await db_session.execute(select(AutofillWorkerJob))).scalars().all()
    assert len(jobs) == 0

    app_row = (
        await db_session.execute(
            select(Application).where(
                Application.candidate_profile_id == profile.id,
                Application.opportunity_id == opp.id,
            )
        )
    ).scalar_one()
    assert app_row.status == ApplicationStatus.SAVED


@pytest.mark.asyncio
async def test_single_active_application_lock_and_legacy_gates_preserved(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    profile, opp1, headers = await _seed_user_profile_and_opp(
        db_session, company="First Co", title="Role One", slug="111"
    )
    opp2 = Opportunity(
        title="Role Two",
        company="Second Co",
        description="Second role.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city="Bengaluru",
        job_url="https://boards.greenhouse.io/second/jobs/222",
        source=OpportunitySource.API,
        source_id=f"gh-{uuid.uuid4().hex[:10]}",
        is_active=True,
    )
    db_session.add(opp2)
    await db_session.commit()
    await db_session.refresh(opp2)
    await _register_worker(db_session, worker_name="windows-laptop-1")

    with (
        patch.object(settings, "AUTOFILL_ENABLED", False),
        patch.object(settings, "AUTOFILL_WORKER_URL", ""),
        patch.object(settings, "AUTOFILL_WORKER_POLLING_ENABLED", True),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            side_effect=lambda url, **_: (url, ["203.0.113.10"]),
        ),
    ):
        r1 = await async_client.post(
            "/api/v1/autofill/apply",
            json={"opportunity_id": str(opp1.id)},
            headers=headers,
        )
        assert r1.status_code == 200, r1.text
        session_id = r1.json()["session_id"]

        # Single-active-application lock still blocks concurrent second opportunity
        r2 = await async_client.post(
            "/api/v1/autofill/apply",
            json={"opportunity_id": str(opp2.id)},
            headers=headers,
        )
        assert r2.status_code == 409

        # Legacy in-process browser endpoints remain disabled when AUTOFILL_ENABLED=False
        insp = await async_client.post(
            f"/api/v1/autofill/{session_id}/inspect",
            headers=headers,
        )
        assert insp.status_code == 503

        exec_resp = await async_client.post(
            f"/api/v1/autofill/{session_id}/execute",
            json={"force": False},
            headers=headers,
        )
        assert exec_resp.status_code == 503

        conf_resp = await async_client.post(
            f"/api/v1/autofill/{session_id}/confirm-submission",
            json={
                "acknowledge_external_submission": True,
                "reviewed_summary_acknowledged": True,
            },
            headers=headers,
        )
        assert conf_resp.status_code == 503

    app_row = (
        await db_session.execute(
            select(Application).where(
                Application.candidate_profile_id == profile.id,
                Application.opportunity_id == opp1.id,
            )
        )
    ).scalar_one()
    assert app_row.status == ApplicationStatus.SAVED
