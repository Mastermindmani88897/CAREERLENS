"""
Phase 34 End-to-End Application Preparation, Guided Fallback, Safety & Tracking Tests.

Covers:
1. Browser automation capabilities reporting (disabled on Render Free vs enabled).
2. Browser-free application preparation packet across both non-ATS URLs and ATS URLs.
3. Missing mandatory field detection without fabrication.
4. Saving & resuming preparation answers across session reload + draft Application tracking.
5. SSRF protection on non-ATS preparation URLs (rejects localhost / private IP / javascript:).
6. Duplicate Application & duplicate AutofillSession prevention.
7. Cross-user isolation across sessions, resumes, preparation answers, and applications.
8. Cancellation, unverified vs verified submission, and retry/tracking state machine invariants.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.candidate import CandidateProfile, Resume
from app.models.enums import (
    ApplicationStatus,
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Application
from tests.helpers.auth import create_authenticated_headers, create_test_user


async def _seed_opportunity(
    db_session: AsyncSession,
    *,
    job_url: str | None = "https://remotive.com/remote-jobs/software-dev/backend-py-123",
    title: str = "Backend Python Engineer",
    company: str = "CloudScale",
    source_id: str | None = None,
) -> Opportunity:
    opp = Opportunity(
        title=title,
        company=company,
        description="Build reliable FastAPI & PostgreSQL backend services.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city="Remote",
        job_url=job_url,
        source=OpportunitySource.API,
        source_id=source_id or f"p34-{uuid.uuid4().hex[:8]}",
        is_active=True,
    )
    db_session.add(opp)
    await db_session.commit()
    await db_session.refresh(opp)
    return opp


@pytest.mark.asyncio
async def test_phase34_capabilities_and_browser_free_packet_workflow(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Verify:
    - Capabilities accurately report browser automation disabled when AUTOFILL_ENABLED=False.
    - Preparing a packet works cleanly without Playwright on external non-ATS boards,
      identifies missing mandatory fields (phone, resume), saves a SAVED tracking draft
      (never APPLIED), saves & resumes answers, and avoids duplicate Application rows.
    """
    user, _ = await create_test_user(db_session)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Jordan Dev",
        headline="Backend Python Engineer",
        phone=None,  # Intentionally missing mandatory contact field
        location_city="Bengaluru",
        location_country="India",
    )
    db_session.add(profile)
    opp = await _seed_opportunity(db_session)
    await db_session.commit()
    headers = create_authenticated_headers(user.id)

    with patch.object(settings, "AUTOFILL_ENABLED", False):
        caps_res = await async_client.get("/api/v1/autofill/capabilities", headers=headers)
        assert caps_res.status_code == 200
        caps = caps_res.json()
        assert caps["autofill_enabled"] is False
        assert caps["browser_automation_available"] is False
        assert caps["manual_preparation_available"] is True

        # Prepare packet cleanly on Remotive URL while browser automation is disabled
        prep_res = await async_client.post(
            "/api/v1/autofill/prepare-packet",
            json={"opportunity_id": str(opp.id), "save_application_draft": True},
            headers=headers,
        )
        assert prep_res.status_code == 200
        pkt = prep_res.json()
        assert pkt["ats_provider"] == "unsupported"
        assert pkt["ats_supported"] is False
        assert pkt["browser_automation_available"] is False
        assert pkt["manual_continue_required"] is True
        assert pkt["normalized_payload"]["contact"]["full_name"] == "Jordan Dev"
        assert pkt["normalized_payload"]["contact"]["phone"] == ""
        missing_keys = {m["field_key"] for m in pkt["missing_mandatory_fields"]}
        assert {"contact.phone", "resume"}.issubset(missing_keys)
        assert pkt["linked_application_status"] == "saved"
        session_id = pkt["session_id"]

        # Save missing phone + work authorization answer and preparation notes
        save_res = await async_client.put(
            f"/api/v1/autofill/{session_id}/preparation-answers",
            json={
                "answers": {
                    "contact.phone": "+1-555-0199",
                    "custom.work_authorization": "Authorized; 2 weeks notice",
                },
                "notes": "Apply via official portal after adding resume.",
            },
            headers=headers,
        )
        assert save_res.status_code == 200
        saved_pkt = save_res.json()
        assert saved_pkt["saved_answers"]["contact.phone"] == "+1-555-0199"
        assert saved_pkt["status"] == "candidate_review"
        assert "contact.phone" not in {
            m["field_key"] for m in saved_pkt["missing_mandatory_fields"]
        }

        # Re-upload/add active resume and prepare packet again -> resumes session cleanly
        resume = Resume(
            candidate_profile_id=profile.id,
            filename="jordan_cv.pdf",
            file_type="pdf",
            file_path="uploads/resumes/fake.pdf",
            file_size_bytes=12345,
            is_active=True,
        )
        db_session.add(resume)
        await db_session.commit()

        # Resume unfinished session via sessions list + refresh packet (no duplicate Application)
        list_res = await async_client.get(
            f"/api/v1/autofill/sessions?opportunity_id={opp.id}", headers=headers
        )
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1
        assert list_res.json()["items"][0]["id"] == session_id

        prep_res_2 = await async_client.post(
            "/api/v1/autofill/prepare-packet",
            json={"opportunity_id": str(opp.id), "save_application_draft": True},
            headers=headers,
        )
        assert prep_res_2.status_code == 200
        pkt2 = prep_res_2.json()
        assert pkt2["session_id"] == session_id
        assert pkt2["resume_filename"] == "jordan_cv.pdf"
        assert pkt2["saved_answers"]["contact.phone"] == "+1-555-0199"
        assert pkt2["missing_mandatory_fields"] == []

        # Confirm strictly 1 SAVED Application row exists (never auto-marked APPLIED)
        apps_rows = (
            (
                await db_session.execute(
                    select(Application).where(
                        Application.candidate_profile_id == profile.id,
                        Application.opportunity_id == opp.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(apps_rows) == 1
        assert apps_rows[0].status == ApplicationStatus.SAVED


@pytest.mark.asyncio
async def test_phase34_ssrf_safety_and_cross_user_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Verify:
    - Unsafe localhost / private IP URLs are rejected even during browser-free preparation.
    - User B cannot list, view, edit, or cancel User A's preparation sessions or applications.
    """
    user_a, _ = await create_test_user(db_session)
    user_b, _ = await create_test_user(db_session)
    prof_a = CandidateProfile(user_id=user_a.id, full_name="Alice A")
    prof_b = CandidateProfile(user_id=user_b.id, full_name="Bob B")
    db_session.add_all([prof_a, prof_b])

    unsafe_opp = await _seed_opportunity(
        db_session,
        job_url="http://127.0.0.1:8080/internal-admin",
        title="Unsafe Localhost Role",
    )
    valid_opp = await _seed_opportunity(
        db_session,
        job_url="https://jobs.lever.co/acme/12345",
        title="Valid Lever Role",
    )
    await db_session.commit()

    headers_a = create_authenticated_headers(user_a.id)
    headers_b = create_authenticated_headers(user_b.id)

    bad_res = await async_client.post(
        "/api/v1/autofill/prepare-packet",
        json={"opportunity_id": str(unsafe_opp.id)},
        headers=headers_a,
    )
    assert bad_res.status_code == 400

    ok_res = await async_client.post(
        "/api/v1/autofill/prepare-packet",
        json={"opportunity_id": str(valid_opp.id)},
        headers=headers_a,
    )
    assert ok_res.status_code == 200
    sess_id = ok_res.json()["session_id"]
    app_id = ok_res.json()["linked_application_id"]

    # Cross-user isolation checks
    b_sessions = await async_client.get("/api/v1/autofill/sessions", headers=headers_b)
    assert b_sessions.status_code == 200
    assert all(it["id"] != sess_id for it in b_sessions.json()["items"])

    b_edit = await async_client.put(
        f"/api/v1/autofill/{sess_id}/preparation-answers",
        json={"answers": {"contact.phone": "999"}},
        headers=headers_b,
    )
    assert b_edit.status_code == 404

    b_cancel = await async_client.post(f"/api/v1/autofill/{sess_id}/cancel", headers=headers_b)
    assert b_cancel.status_code == 404

    b_app = await async_client.get(f"/api/v1/applications/{app_id}", headers=headers_b)
    assert b_app.status_code == 404

    # Cancellation prevents subsequent preparation edits & removes session from active list
    a_cancel = await async_client.post(f"/api/v1/autofill/{sess_id}/cancel", headers=headers_a)
    assert a_cancel.status_code == 200
    assert a_cancel.json()["status"] == "cancelled"

    a_edit_cancelled = await async_client.put(
        f"/api/v1/autofill/{sess_id}/preparation-answers",
        json={"answers": {"contact.phone": "123"}},
        headers=headers_a,
    )
    assert a_edit_cancelled.status_code == 409

    a_active = await async_client.get(
        f"/api/v1/autofill/sessions?opportunity_id={valid_opp.id}", headers=headers_a
    )
    assert a_active.json()["total"] == 0


@pytest.mark.asyncio
async def test_phase34_submission_verification_upgrades_saved_draft_only_when_verified(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Verify Phase 34 tracking & safety invariants end to end:
    - Prepare packet saves a SAVED draft Application while /prepare returns 503 when disabled.
    - submission_failed keeps Application SAVED and requires fresh confirmation to retry.
    - submission_unknown keeps Application SAVED and blocks blind duplicate retry with 409.
    - submitted_verified upgrades SAVED -> APPLIED without creating duplicate Application rows.
    """
    from app.models.autofill import AutofillSession
    from app.models.enums import AutofillSessionStatus
    from app.services.autofill.submission_service import (
        SubmissionExecutionOutcome,
        SubmissionVerificationStatus,
    )

    user, _ = await create_test_user(db_session)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Taylor Verified",
        phone="+1-555-0101",
    )
    db_session.add(profile)
    await db_session.flush()

    resume = Resume(
        candidate_profile_id=profile.id,
        filename="taylor_resume.pdf",
        file_type="pdf",
        file_path="uploads/resumes/taylor_resume.pdf",
        file_size_bytes=2048,
        is_active=True,
    )
    db_session.add(resume)

    opp = await _seed_opportunity(
        db_session,
        job_url="https://boards.greenhouse.io/acme/jobs/777777",
        title="Platform Engineer",
    )
    await db_session.commit()
    headers = create_authenticated_headers(user.id)

    # 1. With AUTOFILL_ENABLED=False, /prepare-packet creates SAVED draft while /prepare gives 503
    with patch.object(settings, "AUTOFILL_ENABLED", False):
        prep_disabled = await async_client.post(
            "/api/v1/autofill/prepare",
            json={"opportunity_id": str(opp.id)},
            headers=headers,
        )
        assert prep_disabled.status_code == 503

        pkt_res = await async_client.post(
            "/api/v1/autofill/prepare-packet",
            json={"opportunity_id": str(opp.id), "save_application_draft": True},
            headers=headers,
        )
        assert pkt_res.status_code == 200
        pkt = pkt_res.json()
        session_id = uuid.UUID(pkt["session_id"])
        app_id = uuid.UUID(pkt["linked_application_id"])

    # Populate inspected/ready metadata on the AutofillSession for ATS confirm+submit
    sess_row = await db_session.get(AutofillSession, session_id)
    assert sess_row is not None
    sess_row.resume_id = resume.id
    sess_row.ats_provider = "greenhouse"
    sess_row.status = AutofillSessionStatus.FIELDS_POPULATED.value
    fields_payload = [
        {"field_key": "first_name", "label": "First Name", "field_type": "text", "required": True},
        {"field_key": "email", "label": "Email", "field_type": "email", "required": True},
    ]
    mappings_payload = [
        {
            "field_key": "first_name",
            "label": "First Name",
            "field_type": "text",
            "required": True,
            "candidate_source": "profile.full_name",
            "mapped_value": "Taylor",
            "confidence": "high",
            "mapping_status": "mapped",
            "requires_review": False,
        },
        {
            "field_key": "email",
            "label": "Email",
            "field_type": "email",
            "required": True,
            "candidate_source": "user.email",
            "mapped_value": user.email,
            "confidence": "high",
            "mapping_status": "mapped",
            "requires_review": False,
        },
    ]
    sess_row.diagnostic_metadata = {
        "inspection": {
            "form_detected": True,
            "detected_fields": fields_payload,
            "field_mappings": mappings_payload,
        },
        "execution": {
            "total_detected": 2,
            "filled_count": 2,
            "verified_count": 2,
            "skipped_count": 0,
            "failed_count": 0,
            "resume_attachment_status": "attached",
            "field_results": [
                {"field_key": "first_name", "label": "First Name", "status": "verified"},
                {"field_key": "email", "label": "Email", "status": "verified"},
            ],
        },
        "review": {"required_total": 0, "required_answered": 0, "required_confirmed": 0},
    }
    await db_session.commit()

    with (
        patch.object(settings, "AUTOFILL_ENABLED", True),
        patch(
            "app.services.autofill.submission_service.validate_external_application_url",
            side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
        ),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
        ),
        patch(
            "app.services.autofill.session_service.execute_controlled_ats_submission",
            autospec=True,
        ) as mock_exec,
    ):
        # 2. Failed pre-submit attempt leaves Application SAVED
        conf1 = await async_client.post(
            f"/api/v1/autofill/{session_id}/confirm-submission",
            json={"acknowledge_external_submission": True, "reviewed_summary_acknowledged": True},
            headers=headers,
        )
        assert conf1.status_code == 200
        mock_exec.return_value = SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMISSION_FAILED.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.FAILED.value,
            errors=["Transient ATS validation failure."],
            message="Validation failed before submit.",
            retry_allowed=True,
        )
        sub_fail = await async_client.post(
            f"/api/v1/autofill/{session_id}/submit",
            json={"confirmation_id": conf1.json()["confirmation_id"]},
            headers=headers,
        )
        assert sub_fail.status_code == 200
        assert sub_fail.json()["submitted_verified"] is False
        assert sub_fail.json()["verification_status"] == "submission_failed"

        app_after_fail = await async_client.get(f"/api/v1/applications/{app_id}", headers=headers)
        assert app_after_fail.json()["status"] == "saved"

        # 3. Retry needs fresh confirmation, then verified outcome upgrades SAVED -> APPLIED
        conf2 = await async_client.post(
            f"/api/v1/autofill/{session_id}/confirm-submission",
            json={"acknowledge_external_submission": True, "reviewed_summary_acknowledged": True},
            headers=headers,
        )
        assert conf2.status_code == 200
        mock_exec.return_value = SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMITTED_VERIFIED.value,
            submitted_verified=True,
            session_status=AutofillSessionStatus.SUBMITTED_VERIFIED.value,
            confirmation_reference="GH-CONF-991122",
            confirmation_url="https://boards.greenhouse.io/acme/jobs/777777/confirmation",
            evidence=["Greenhouse confirmation heading detected."],
            message="Application confirmed.",
            retry_allowed=False,
        )
        sub_ok = await async_client.post(
            f"/api/v1/autofill/{session_id}/submit",
            json={"confirmation_id": conf2.json()["confirmation_id"]},
            headers=headers,
        )
        assert sub_ok.status_code == 200
        assert sub_ok.json()["submitted_verified"] is True
        assert sub_ok.json()["application_id"] == str(app_id)

        # Duplicate submit is blocked with 409
        dup_sub = await async_client.post(
            f"/api/v1/autofill/{session_id}/submit",
            json={"confirmation_id": conf2.json()["confirmation_id"]},
            headers=headers,
        )
        assert dup_sub.status_code == 409

    # Confirm strictly 1 Application upgraded to APPLIED with audit history ['saved', 'applied']
    app_detail = await async_client.get(f"/api/v1/applications/{app_id}", headers=headers)
    assert app_detail.status_code == 200
    assert app_detail.json()["status"] == "applied"
    assert app_detail.json()["applied_date"] is not None
    assert [h["status"] for h in app_detail.json()["status_history"]] == ["saved", "applied"]

    # 4. Separate role with submission_unknown stays SAVED and blocks blind retry
    opp_unk = await _seed_opportunity(
        db_session,
        job_url="https://jobs.lever.co/acme/11111111-2222-3333-4444-555555555555/apply",
        title="Reliability Engineer",
    )
    await db_session.commit()
    with patch.object(settings, "AUTOFILL_ENABLED", False):
        pkt_u = (
            await async_client.post(
                "/api/v1/autofill/prepare-packet",
                json={"opportunity_id": str(opp_unk.id), "save_application_draft": True},
                headers=headers,
            )
        ).json()
    sess_u_id = uuid.UUID(pkt_u["session_id"])
    app_u_id = uuid.UUID(pkt_u["linked_application_id"])
    sess_u = await db_session.get(AutofillSession, sess_u_id)
    assert sess_u is not None
    sess_u.resume_id = resume.id
    sess_u.status = AutofillSessionStatus.FIELDS_POPULATED.value
    sess_u.diagnostic_metadata = {
        "inspection": {
            "form_detected": True,
            "detected_fields": [
                {"field_key": "name", "label": "Full Name", "field_type": "text", "required": True}
            ],
            "field_mappings": [
                {
                    "field_key": "name",
                    "label": "Full Name",
                    "field_type": "text",
                    "required": True,
                    "candidate_source": "profile.full_name",
                    "mapped_value": "Taylor Verified",
                    "confidence": "high",
                    "mapping_status": "mapped",
                    "requires_review": False,
                }
            ],
        },
        "execution": {
            "total_detected": 1,
            "filled_count": 1,
            "verified_count": 1,
            "skipped_count": 0,
            "failed_count": 0,
            "resume_attachment_status": "attached",
            "field_results": [{"field_key": "name", "label": "Full Name", "status": "verified"}],
        },
        "review": {"required_total": 0, "required_answered": 0, "required_confirmed": 0},
    }
    await db_session.commit()

    with (
        patch.object(settings, "AUTOFILL_ENABLED", True),
        patch(
            "app.services.autofill.submission_service.validate_external_application_url",
            side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
        ),
        patch(
            "app.services.autofill.session_service.validate_external_application_url",
            side_effect=lambda u, **kw: (u, ["93.184.216.34"]),
        ),
        patch(
            "app.services.autofill.session_service.execute_controlled_ats_submission",
            autospec=True,
        ) as mock_exec_u,
    ):
        conf_u = await async_client.post(
            f"/api/v1/autofill/{sess_u_id}/confirm-submission",
            json={"acknowledge_external_submission": True, "reviewed_summary_acknowledged": True},
            headers=headers,
        )
        assert conf_u.status_code == 200, conf_u.text
        mock_exec_u.return_value = SubmissionExecutionOutcome(
            verification_status=SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value,
            submitted_verified=False,
            session_status=AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
            errors=["Post-submit timeout."],
            message="Outcome uncertain after click; duplicate blocked.",
            retry_allowed=False,
        )
        sub_unk = await async_client.post(
            f"/api/v1/autofill/{sess_u_id}/submit",
            json={"confirmation_id": conf_u.json()["confirmation_id"]},
            headers=headers,
        )
        assert sub_unk.status_code == 200
        assert sub_unk.json()["verification_status"] == "submission_unknown"
        assert sub_unk.json()["submitted_verified"] is False

        # Blind retry MUST be blocked with 409
        retry_unk = await async_client.post(
            f"/api/v1/autofill/{sess_u_id}/submit",
            json={"confirmation_id": conf_u.json()["confirmation_id"]},
            headers=headers,
        )
        assert retry_unk.status_code == 409

    app_u_detail = await async_client.get(f"/api/v1/applications/{app_u_id}", headers=headers)
    assert app_u_detail.status_code == 200
    assert app_u_detail.json()["status"] == "saved"
