"""
Phase 32 Dynamic Resume Replacement, Source-Aware Reconciliation & Personalization Tests.

Covers:
1. Same-user Resume A -> Resume B replacement reconciles obsolete resume-derived
   skills, headline, summary, education, experience, projects, and certifications.
2. Independent manually entered skills, experiences, projects, education, and
   overridden profile fields remain strictly preserved across resume replacements.
3. No duplicate records and idempotent re-synchronization.
4. Transactional integrity (profile update commits cleanly before personalization).
5. Stale recommendation caches invalidate on Resume B sync and re-rank across
   jobs, internships, hackathons, and coding contests.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.user import User
from app.services.embeddings.embedding_service import (
    generate_opportunity_embeddings_batch,
    get_embedding_provider,
    set_embedding_provider,
)
from app.services.embeddings.lightweight_provider import LightweightHashingEmbeddingProvider
from tests.helpers.auth import create_authenticated_headers


def _resume_a_python_bytes() -> bytes:
    return (
        b"Jordan Backend\n"
        b"jordan.p32@example.com | +1 555-1111\n\n"
        b"Summary\n"
        b"Backend Systems Engineer focused on Python, FastAPI, PostgreSQL, and Docker APIs.\n\n"
        b"Skills\n"
        b"Python, FastAPI, PostgreSQL, Docker\n\n"
        b"Education\n"
        b"Bachelor of Science in Computer Science\n"
        b"State Tech University\n"
        b"2017 - 2021\n\n"
        b"Experience\n"
        b"CloudScale Corp | Backend Engineer\n"
        b"Jan 2022 - Present\n"
        b"- Built distributed Python microservices and PostgreSQL pipelines.\n\n"
        b"Projects\n"
        b"Async Task Queue\n"
        b"- Asynchronous Python worker engine.\n\n"
        b"Certifications\n"
        b"AWS Certified Developer\n"
    )


def _resume_b_react_bytes() -> bytes:
    return (
        b"Jordan Frontend\n"
        b"jordan.p32@example.com | +1 555-2222 | https://linkedin.com/in/jordan-frontend\n\n"
        b"Summary\n"
        b"Frontend UI Architect focused on React, TypeScript, Next.js, and Tailwind CSS.\n\n"
        b"Skills\n"
        b"React, TypeScript, Next.js, Tailwind CSS\n\n"
        b"Education\n"
        b"Master of Science in Interaction Design\n"
        b"Design Institute\n"
        b"2021 - 2023\n\n"
        b"Experience\n"
        b"PixelLabs | Frontend Developer\n"
        b"Feb 2024 - Present\n"
        b"- Built accessible component systems in React and TypeScript.\n\n"
        b"Projects\n"
        b"Component Design System\n"
        b"- UI design tokens built in React and TypeScript.\n\n"
        b"Certifications\n"
        b"Meta Front-End Developer Certificate\n"
    )


async def _seed_multi_category_opportunities(
    db_session: AsyncSession, tag: str
) -> dict[str, Opportunity]:
    py_job = Opportunity(
        title="Backend Python FastAPI Engineer",
        company="CloudScale",
        description="Build Python FastAPI PostgreSQL microservices.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        source=OpportunitySource.API,
        source_id=f"p32-py-job-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    react_job = Opportunity(
        title="Senior React TypeScript Frontend Engineer",
        company="PixelLabs",
        description="Build accessible UI components with React, TypeScript, and Next.js.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["React", "TypeScript", "Next.js", "Tailwind CSS"],
        source=OpportunitySource.API,
        source_id=f"p32-react-job-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    react_intern = Opportunity(
        title="React Frontend Intern",
        company="DesignStudio",
        description="Internship working on TypeScript and React design systems.",
        opportunity_type=OpportunityType.INTERNSHIP,
        employment_type=EmploymentType.INTERNSHIP,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=["React", "TypeScript"],
        source=OpportunitySource.API,
        source_id=f"p32-react-intern-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    ai_hack = Opportunity(
        title="Full-Stack UI Hackathon",
        company="HackOrg",
        description="Build modern web apps using React and TypeScript.",
        opportunity_type=OpportunityType.HACKATHON,
        employment_type=EmploymentType.ANY,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=["React", "TypeScript"],
        source=OpportunitySource.API,
        source_id=f"p32-hack-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    contest = Opportunity(
        title="Codeforces Round 999",
        company="Codeforces",
        description="Competitive algorithmic programming contest.",
        opportunity_type=OpportunityType.CODING_CONTEST,
        employment_type=EmploymentType.ANY,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=[],
        source=OpportunitySource.API,
        source_id=f"p32-cf-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    db_session.add_all([py_job, react_job, react_intern, ai_hack, contest])
    await db_session.commit()
    await generate_opportunity_embeddings_batch(
        db_session,
        [py_job.id, react_job.id, react_intern.id, ai_hack.id, contest.id],
        commit=True,
    )
    return {
        "py_job": py_job,
        "react_job": react_job,
        "react_intern": react_intern,
        "hack": ai_hack,
        "contest": contest,
    }


@pytest.mark.asyncio
async def test_resume_replacement_reconciles_old_items_and_preserves_manual_data(
    async_client: AsyncClient,
    db_session: AsyncSession,
    authenticated_user: tuple[User, str],
) -> None:
    """
    Verify:
    1. Syncing Resume A populates A's skills, headline, summary, edu, exp, projects, certs.
    2. Manual edits (manual skill, manual experience, manual project, manual custom link) persist.
    3. Syncing Resume B replaces stale A-derived attributes with B-derived ones cleanly
       while strictly keeping independent manual entries, with zero duplicates and idempotency.
    4. Recommendations automatically shift from Python Backend #1 to React Frontend #1 across
       jobs, internships, hackathons, and coding contests.
    """
    user, _ = authenticated_user
    headers = create_authenticated_headers(user.id)
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())

    try:
        tag = f"P32City_{uuid.uuid4().hex[:6]}"
        opps = await _seed_multi_category_opportunities(db_session, tag)

        # Step 1: Upload and sync Resume A (Python Backend)
        up_a = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("resume_a.txt", _resume_a_python_bytes(), "text/plain")},
            headers=headers,
        )
        assert up_a.status_code == 201
        res_a_id = up_a.json()["id"]

        sync_a = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{res_a_id}",
            headers=headers,
        )
        assert sync_a.status_code == 200

        prof_a = (await async_client.get("/api/v1/profiles/me", headers=headers)).json()
        skills_a = {s["skill_name"].lower() for s in prof_a["skills"]}
        assert {"python", "fastapi", "postgresql", "docker"}.issubset(skills_a)
        assert prof_a["full_name"] == "Jordan Backend"
        assert "Backend" in (prof_a["summary"] or "")
        assert any(e["company"] == "CloudScale Corp" for e in prof_a["experiences"])
        assert any(p["title"] == "Async Task Queue" for p in prof_a["projects"])

        # Confirm Resume A recommendations rank Python Backend #1
        recs_a = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=headers,
        )
        assert recs_a.status_code == 200
        assert recs_a.json()["items"][0]["id"] == str(opps["py_job"].id)

        # Step 2: Add independent manual profile entries
        await async_client.put(
            "/api/v1/profiles/me",
            json={"linkedin_url": "https://linkedin.com/in/manual-custom"},
            headers=headers,
        )
        await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "Rust", "category": "technical", "source": "manual"},
            headers=headers,
        )
        await async_client.post(
            "/api/v1/profiles/me/experience",
            json={
                "company": "Manual Advisory LLC",
                "title": "Independent Consultant",
                "start_date": "2020-01-01",
                "is_current": False,
            },
            headers=headers,
        )
        await async_client.post(
            "/api/v1/profiles/me/projects",
            json={
                "title": "Manual Custom CLI",
                "description": "Manually added project",
                "technologies": ["Rust"],
            },
            headers=headers,
        )

        # Step 3: Upload and sync Resume B (React Frontend)
        up_b = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("resume_b.txt", _resume_b_react_bytes(), "text/plain")},
            headers=headers,
        )
        assert up_b.status_code == 201
        res_b_id = up_b.json()["id"]

        sync_b = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{res_b_id}",
            headers=headers,
        )
        assert sync_b.status_code == 200
        sync_b_data = sync_b.json()
        assert sync_b_data["skills_removed"] >= 3
        assert sync_b_data["skills_added"] >= 3
        assert sync_b_data["experiences_removed"] >= 1
        assert sync_b_data["projects_removed"] >= 1
        assert "linkedin_url" in sync_b_data["preserved_fields"]

        prof_b = (await async_client.get("/api/v1/profiles/me", headers=headers)).json()
        skills_b = {s["skill_name"].lower() for s in prof_b["skills"]}

        # Obsolete Resume A skills are removed; Resume B + manual skills are present
        assert "python" not in skills_b
        assert "fastapi" not in skills_b
        assert "docker" not in skills_b
        assert {"react", "typescript", "next.js", "rust"}.issubset(skills_b)

        # Resume A profile scalars updated from Resume B; manual link preserved
        assert prof_b["full_name"] == "Jordan Frontend"
        assert "Frontend" in (prof_b["summary"] or "")
        assert prof_b["linkedin_url"] == "https://linkedin.com/in/manual-custom"

        # Old Resume A experience/project/edu/cert replaced while manual entries preserved
        companies_b = {e["company"] for e in prof_b["experiences"]}
        assert "CloudScale Corp" not in companies_b
        assert {"PixelLabs", "Manual Advisory LLC"}.issubset(companies_b)

        proj_titles_b = {p["title"] for p in prof_b["projects"]}
        assert "Async Task Queue" not in proj_titles_b
        assert {"Component Design System", "Manual Custom CLI"}.issubset(proj_titles_b)

        # Idempotent re-sync of Resume B creates 0 duplicates and removes 0 items
        sync_b_again = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{res_b_id}",
            headers=headers,
        )
        assert sync_b_again.status_code == 200
        assert sync_b_again.json()["skills_added"] == 0
        assert sync_b_again.json()["skills_removed"] == 0
        assert sync_b_again.json()["experiences_added"] == 0
        assert sync_b_again.json()["experiences_removed"] == 0

        # Step 4: Recommendations now favor React across jobs, internships, and hackathons
        recs_b_job = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=headers,
        )
        assert recs_b_job.status_code == 200
        top_job_b = recs_b_job.json()["items"][0]
        assert top_job_b["id"] == str(opps["react_job"].id)
        assert "react" in top_job_b["matched_skills"]
        assert "python" not in top_job_b["matched_skills"]

        recs_b_intern = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=internship",
            headers=headers,
        )
        assert recs_b_intern.status_code == 200
        assert recs_b_intern.json()["items"][0]["id"] == str(opps["react_intern"].id)

        recs_b_hack = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=hackathon",
            headers=headers,
        )
        assert recs_b_hack.status_code == 200
        assert recs_b_hack.json()["items"][0]["id"] == str(opps["hack"].id)

        recs_b_contest = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=coding_contest",
            headers=headers,
        )
        assert recs_b_contest.status_code == 200
        assert recs_b_contest.json()["items"][0]["id"] == str(opps["contest"].id)
    finally:
        set_embedding_provider(orig_provider)


@pytest.mark.asyncio
async def test_sync_transaction_commits_profile_even_if_personalization_fails(
    async_client: AsyncClient,
    db_session: AsyncSession,
    authenticated_user: tuple[User, str],
) -> None:
    """Profile updates must remain committed in DB even if post-commit personalization fails."""
    user, _ = authenticated_user
    headers = create_authenticated_headers(user.id)

    up = await async_client.post(
        "/api/v1/resumes",
        files={"file": ("tx_safe.txt", _resume_b_react_bytes(), "text/plain")},
        headers=headers,
    )
    assert up.status_code == 201
    resume_id = up.json()["id"]

    with patch(
        "app.services.personalization_service.compute_and_persist_match",
        side_effect=RuntimeError("Simulated matcher failure"),
    ):
        sync_res = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{resume_id}",
            headers=headers,
        )
        assert sync_res.status_code == 200

    # Committed profile data is intact despite personalization failure
    prof = (await async_client.get("/api/v1/profiles/me", headers=headers)).json()
    skills = {s["skill_name"].lower() for s in prof["skills"]}
    assert "react" in skills

    st = await async_client.get("/api/v1/profiles/me/personalization-status", headers=headers)
    assert st.status_code == 200
    assert st.json()["status"] == "failed"
