"""
Phase 33 Recommendation Quality Validation Tests.

Covers real-world recommendation quality, relevance, category handling,
noisy-tag defense, duplicate suppression, and 6 distinct candidate archetypes:
1. Python/backend candidate
2. React/frontend candidate
3. Full-stack candidate
4. Candidate with limited skills
5. Candidate with manually added skills (no resume)
6. Candidate with no uploaded resume (headline/summary-only vs insufficient content)
Plus:
- Separate category coverage (job, internship, hackathon, coding_contest)
- Honest explanations on zero-skill listings (no "0 required skills matched" claims)
- Noise board-tag stripping ('R&D', 'Remote', 'programming') & fallback skill extraction
- Duplicate opportunity suppression and pagination integrity
"""

from __future__ import annotations

import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.candidate import CandidateProfile, Skill
from app.models.enums import (
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    SkillSource,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.services.embeddings.embedding_service import (
    generate_opportunity_embeddings_batch,
    get_embedding_provider,
    set_embedding_provider,
)
from app.services.embeddings.lightweight_provider import LightweightHashingEmbeddingProvider
from app.services.matching_service import compute_hybrid_match
from tests.helpers.auth import create_authenticated_headers, create_test_user


async def _seed_diverse_catalog(db_session: AsyncSession, tag: str) -> dict[str, Opportunity]:
    """Seed synthetic opportunities spanning all 4 categories + noisy tags + duplicate."""
    py_job = Opportunity(
        title="Backend Python FastAPI Engineer",
        company="CloudScale Inc",
        description="Build distributed Python FastAPI PostgreSQL microservices on Docker.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        preferred_skills=["Redis"],
        source=OpportunitySource.API,
        source_id=f"p33-py-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    react_job = Opportunity(
        title="Senior React TypeScript Frontend Engineer",
        company="PixelCraft",
        description="Build accessible UI apps with React, TypeScript, Next.js, Tailwind CSS.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["React", "TypeScript", "Next.js", "Tailwind CSS"],
        source=OpportunitySource.API,
        source_id=f"p33-react-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    fullstack_job = Opportunity(
        title="Full-Stack Python & React Engineer",
        company="OmniStack",
        description=(
            "Build end-to-end systems using Python, FastAPI, PostgreSQL, React, TypeScript."
        ),
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["Python", "FastAPI", "React", "TypeScript", "PostgreSQL"],
        source=OpportunitySource.API,
        source_id=f"p33-fs-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    # Cross-source duplicate of py_job with different URL/source_id
    py_dup = Opportunity(
        title="Backend Python FastAPI Engineer",
        company="CloudScale Inc",
        description="Cross-posted listing for Python FastAPI PostgreSQL Docker engineer.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        job_url=f"https://mirror.example.com/jobs/{tag}",
        source=OpportunitySource.REMOTEOK,
        source_id=f"p33-py-dup-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    ml_intern_noisy_tag = Opportunity(
        title="Machine Learning Engineer Intern - Computer Vision",
        company="Harmattan AI",
        description="Apply Python and Machine Learning to real-time computer vision.",
        opportunity_type=OpportunityType.INTERNSHIP,
        employment_type=EmploymentType.INTERNSHIP,
        work_mode=WorkMode.HYBRID,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["R&D", "Remote"],  # Board noise tags that previously hid Python/ML
        source=OpportunitySource.ARBEITNOW,
        source_id=f"p33-ml-intern-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    marketing_intern = Opportunity(
        title="Brand and Communications Associate",
        company="Planet Media",
        description="Support public relations, press releases, and brand messaging campaigns.",
        opportunity_type=OpportunityType.INTERNSHIP,
        employment_type=EmploymentType.INTERNSHIP,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=["Remote", "Public Relations"],
        source=OpportunitySource.ARBEITNOW,
        source_id=f"p33-mkt-intern-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    py_hackathon = Opportunity(
        title="AI & Python Builders Hackathon",
        company="TechUniversity",
        description="48-hour hackathon focused on Python, FastAPI, and Machine Learning APIs.",
        opportunity_type=OpportunityType.HACKATHON,
        employment_type=EmploymentType.ANY,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=["Python", "Machine Learning"],
        source=OpportunitySource.API,
        source_id=f"p33-py-hack-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    cf_contest = Opportunity(
        title="Codeforces Round 999 (Div. 2)",
        company="Codeforces",
        description="Codeforces contest: Round 999. Type: CF. Duration: 2h 0m. Phase: BEFORE.",
        opportunity_type=OpportunityType.CODING_CONTEST,
        employment_type=EmploymentType.ANY,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.ANY,
        location_city=tag,
        required_skills=[],
        source=OpportunitySource.CODEFORCES,
        source_id=f"p33-cf-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )

    all_opps = [
        py_job,
        react_job,
        fullstack_job,
        py_dup,
        ml_intern_noisy_tag,
        marketing_intern,
        py_hackathon,
        cf_contest,
    ]
    db_session.add_all(all_opps)
    await db_session.commit()
    await generate_opportunity_embeddings_batch(db_session, [o.id for o in all_opps], commit=True)
    return {
        "py_job": py_job,
        "react_job": react_job,
        "fullstack_job": fullstack_job,
        "py_dup": py_dup,
        "ml_intern": ml_intern_noisy_tag,
        "marketing_intern": marketing_intern,
        "py_hackathon": py_hackathon,
        "cf_contest": cf_contest,
    }


@pytest.mark.asyncio
async def test_phase33_candidate_archetypes_category_coverage_and_dedup(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Validate recommendation quality across Python, React, Full-Stack, and
    Limited-Skill candidates, across all 4 opportunity categories.
    """
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())

    try:
        tag = f"P33City_{uuid.uuid4().hex[:6]}"
        opps = await _seed_diverse_catalog(db_session, tag)

        # 1. Python Backend Candidate
        u_py, _ = await create_test_user(db_session)
        await db_session.commit()
        h_py = create_authenticated_headers(u_py.id)
        res_py = (
            b"Jordan Python\njordan.py@example.com\n\n"
            b"Summary\nBackend Python Engineer using FastAPI, PostgreSQL, Docker.\n\n"
            b"Skills\nPython, FastAPI, PostgreSQL, Docker\n"
        )
        up_py = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("py.txt", res_py, "text/plain")},
            headers=h_py,
        )
        assert up_py.status_code == 201
        sync_py = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{up_py.json()['id']}", headers=h_py
        )
        assert sync_py.status_code == 200

        t0 = time.perf_counter()
        recs_py_jobs = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=h_py,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert recs_py_jobs.status_code == 200
        assert elapsed_ms < 3000

        py_items = recs_py_jobs.json()["items"]
        # Cross-source duplicate collapsed: 3 unique jobs, not 4
        assert recs_py_jobs.json()["total"] == 3
        assert len(py_items) == 3
        assert py_items[0]["id"] in {str(opps["py_job"].id), str(opps["py_dup"].id)}
        assert py_items[-1]["id"] == str(opps["react_job"].id)
        assert "react" not in py_items[-1]["matched_skills"]
        assert "react" in py_items[-1]["missing_skills"]

        # Category: Internship — ML Intern with noisy ['R&D', 'Remote'] beats PR intern
        recs_py_intern = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=internship",
            headers=h_py,
        )
        assert recs_py_intern.status_code == 200
        intern_items = recs_py_intern.json()["items"]
        assert intern_items[0]["id"] == str(opps["ml_intern"].id)
        assert "python" in intern_items[0]["matched_skills"]
        assert "r&d" not in intern_items[0]["missing_skills"]
        assert "remote" not in intern_items[0]["missing_skills"]

        # Category: Hackathon
        recs_py_hack = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=hackathon",
            headers=h_py,
        )
        assert recs_py_hack.status_code == 200
        assert recs_py_hack.json()["items"][0]["id"] == str(opps["py_hackathon"].id)
        assert "python" in recs_py_hack.json()["items"][0]["matched_skills"]

        # Category: Coding Contest (no required skills) — must NOT claim "0 required skills matched"
        recs_cf = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=coding_contest",
            headers=h_py,
        )
        assert recs_cf.status_code == 200
        cf_item = recs_cf.json()["items"][0]
        assert cf_item["id"] == str(opps["cf_contest"].id)
        assert all("0 required skills matched" not in r for r in cf_item["match_reasons"])
        assert cf_item["match_score"] < py_items[0]["match_score"]

        # 2. React Frontend Candidate
        u_fe, _ = await create_test_user(db_session)
        await db_session.commit()
        h_fe = create_authenticated_headers(u_fe.id)
        res_fe = (
            b"Taylor React\ntaylor.react@example.com\n\n"
            b"Summary\nFrontend React UI Engineer using TypeScript, Next.js, Tailwind CSS.\n\n"
            b"Skills\nReact, TypeScript, Next.js, Tailwind CSS\n"
        )
        up_fe = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("fe.txt", res_fe, "text/plain")},
            headers=h_fe,
        )
        assert up_fe.status_code == 201
        await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{up_fe.json()['id']}", headers=h_fe
        )
        recs_fe = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=h_fe,
        )
        assert recs_fe.status_code == 200
        fe_items = recs_fe.json()["items"]
        assert fe_items[0]["id"] == str(opps["react_job"].id)
        assert "tailwind css" in fe_items[0]["matched_skills"]

        # 3. Full-Stack Candidate
        u_fs, _ = await create_test_user(db_session)
        await db_session.commit()
        h_fs = create_authenticated_headers(u_fs.id)
        res_fs = (
            b"Alex FullStack\nalex.fs@example.com\n\n"
            b"Summary\nFull-Stack Engineer in Python, FastAPI, PostgreSQL, React, TypeScript.\n\n"
            b"Skills\nPython, FastAPI, PostgreSQL, React, TypeScript\n"
        )
        up_fs = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("fs.txt", res_fs, "text/plain")},
            headers=h_fs,
        )
        await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{up_fs.json()['id']}", headers=h_fs
        )
        recs_fs = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=h_fs,
        )
        assert recs_fs.status_code == 200
        assert recs_fs.json()["items"][0]["id"] == str(opps["fullstack_job"].id)
        assert len(recs_fs.json()["items"][0]["matched_skills"]) == 5

        # 4. Limited-Skill Candidate (only Flask -> partially bridges to FastAPI/Python)
        u_lim, _ = await create_test_user(db_session)
        p_lim = CandidateProfile(
            user_id=u_lim.id,
            full_name="Limited Skill Candidate",
            headline="Junior Backend Developer",
        )
        db_session.add(p_lim)
        await db_session.flush()
        db_session.add(
            Skill(
                candidate_profile_id=p_lim.id,
                skill_name="Flask",
                category=SkillCategory.TECHNICAL,
                source=SkillSource.MANUAL,
            )
        )
        await db_session.commit()
        h_lim = create_authenticated_headers(u_lim.id)

        recs_lim = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=h_lim,
        )
        assert recs_lim.status_code == 200
        lim_items = recs_lim.json()["items"]
        assert lim_items[0]["id"] in {str(opps["py_job"].id), str(opps["py_dup"].id)}
        assert "python" in lim_items[0]["missing_skills"]
        assert any("flask" in p.lower() for p in lim_items[0]["partially_matching_skills"])
    finally:
        set_embedding_provider(orig_provider)


@pytest.mark.asyncio
async def test_phase33_manual_skills_and_no_resume_candidates(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Validate:
    - Candidate with no uploaded resume but manual skills shifts recommendations dynamically.
    - Candidate with no uploaded resume and only headline/summary receives valid rankings without
      fabricated skills.
    - Truly empty profile returns HTTP 400 clearly.
    """
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())

    try:
        tag = f"P33Man_{uuid.uuid4().hex[:6]}"
        opps = await _seed_diverse_catalog(db_session, tag)

        # 5. Candidate with manually added skills (never uploads a resume)
        u_man, _ = await create_test_user(db_session)
        await db_session.commit()
        h_man = create_authenticated_headers(u_man.id)

        await async_client.put(
            "/api/v1/profiles/me",
            json={"headline": "Software Engineer", "summary": "Building modern applications"},
            headers=h_man,
        )
        await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "React", "category": "technical", "source": "manual"},
            headers=h_man,
        )
        await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "TypeScript", "category": "technical", "source": "manual"},
            headers=h_man,
        )

        rec_react = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job",
            headers=h_man,
        )
        assert rec_react.status_code == 200
        assert rec_react.json()["items"][0]["id"] == str(opps["react_job"].id)

        # 6a. Candidate with NO uploaded resume and NO skills (headline & summary only)
        u_no_res, _ = await create_test_user(db_session)
        await db_session.commit()
        h_no_res = create_authenticated_headers(u_no_res.id)

        await async_client.put(
            "/api/v1/profiles/me",
            json={
                "headline": "Backend Python FastAPI Engineer",
                "summary": "PostgreSQL and Docker microservice specialist",
            },
            headers=h_no_res,
        )
        rec_no_res = await async_client.get(
            f"/api/v1/recommendations/?location={tag}&opportunity_type=job&page=1&page_size=2",
            headers=h_no_res,
        )
        assert rec_no_res.status_code == 200
        body = rec_no_res.json()
        assert body["page"] == 1
        assert body["page_size"] == 2
        assert len(body["items"]) == 2
        for item in body["items"]:
            assert item["matched_skills"] == []

        # 6b. Truly empty profile returns HTTP 400 clearly
        u_empty, _ = await create_test_user(db_session)
        db_session.add(CandidateProfile(user_id=u_empty.id, full_name="Blank User"))
        await db_session.commit()
        h_empty = create_authenticated_headers(u_empty.id)
        rec_empty = await async_client.get("/api/v1/recommendations/", headers=h_empty)
        assert rec_empty.status_code == 400
        assert "insufficient content" in rec_empty.json()["detail"].lower()
    finally:
        set_embedding_provider(orig_provider)


def test_phase33_matching_no_zero_skill_hallucination_and_512mb_safety() -> None:
    """Ensure zero-skill opportunities never emit bogus strength text or load PyTorch."""
    provider = LightweightHashingEmbeddingProvider()
    assert provider.dimension == 384

    backend_dir = Path(__file__).resolve().parents[1]
    probe = (
        "import json, sys; "
        "from app.services.embeddings.lightweight_provider import "
        "LightweightHashingEmbeddingProvider; "
        "from app.services import matching_service, recommendation_service; "
        "vec = LightweightHashingEmbeddingProvider().embed_text('Python FastAPI backend'); "
        "heavy = [m for m in ('torch', 'sentence_transformers', 'transformers') "
        "if m in sys.modules]; "
        "print(json.dumps({'dim': len(vec), 'heavy': heavy}))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        check=True,
    )
    assert '"heavy": []' in proc.stdout
    assert '"dim": 384' in proc.stdout

    profile = CandidateProfile(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        full_name="Test Candidate",
        preferred_work_mode=WorkMode.ANY,
        preferred_employment_type=EmploymentType.ANY,
    )
    opp = Opportunity(
        id=uuid.uuid4(),
        title="Algorithmic Contest 101",
        company="Codeforces",
        description="Public competitive programming contest.",
        opportunity_type=OpportunityType.CODING_CONTEST,
        employment_type=EmploymentType.ANY,
        work_mode=WorkMode.ANY,
        required_education_level=EducationLevel.ANY,
        required_skills=[],
        preferred_skills=[],
    )
    result = compute_hybrid_match(profile, opp, semantic_similarity=0.1)
    strengths = result["explanation"]["strengths"]
    assert all("0 required skills matched" not in s for s in strengths)
    assert all("Education meets requirement (any)" not in s for s in strengths)
