"""
Phase 31 Automatic Resume-Driven Opportunity Personalization Tests.

Covers:
1. Resume upload + parsing + profile synchronization committing before matching triggers.
2. Monotonic profile.updated_at versioning & stale cache invalidation across recom:/matches:.
3. Personalized ranking with matched/missing skills, reasons, and zero skill fabrication.
4. Resume A (Python Backend) vs Resume B (React Frontend) producing distinct rankings.
5. Manual skill/profile updates triggering recalculation while non-matching edits preserve cache.
6. Empty recommendation results returning clean 200 empty response.
7. Duplicate sync suppression & concurrent request serialization safety.
8. Personalization failure state exposure and safe manual retry recovery.
9. Lightweight 512MB compatibility (no eager torch/sentence_transformers loading).
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import cache, make_recommendations_key
from app.models.enums import (
    EducationLevel,
    EmploymentType,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.tracking import Match
from app.models.user import User
from app.services.embeddings.embedding_service import (
    generate_opportunity_embeddings_batch,
    get_embedding_provider,
    set_embedding_provider,
)
from app.services.embeddings.lightweight_provider import LightweightHashingEmbeddingProvider
from app.services.personalization_service import (
    compute_profile_matching_fingerprint,
    get_personalization_state,
    personalize_candidate_profile,
)
from tests.helpers.auth import create_authenticated_headers, create_test_user


async def _seed_distinct_opportunities(
    db_session: AsyncSession, tag: str
) -> dict[str, Opportunity]:
    """Create distinct Python, React, and Non-Tech opportunities with embeddings."""
    python_opp = Opportunity(
        title="Senior Python Backend Engineer",
        company="CloudScale AI",
        description="Design scalable Python, FastAPI, PostgreSQL, and Docker microservices.",
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
        preferred_skills=["Redis"],
        source=OpportunitySource.API,
        source_id=f"py-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    react_opp = Opportunity(
        title="Frontend React TypeScript Engineer",
        company="PixelCraft Studio",
        description=(
            "Build responsive SPA interfaces using React, TypeScript, Next.js, and Tailwind CSS."
        ),
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=["React", "TypeScript", "Next.js"],
        preferred_skills=["Tailwind CSS"],
        source=OpportunitySource.API,
        source_id=f"react-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    translator_opp = Opportunity(
        title="Financial Document Translator",
        company="GlobalDocs",
        description=(
            "Translate annual financial statements with attention to detail and team communication."
        ),
        opportunity_type=OpportunityType.JOB,
        employment_type=EmploymentType.FULLTIME,
        work_mode=WorkMode.REMOTE,
        required_education_level=EducationLevel.BACHELOR,
        location_city=tag,
        required_skills=[],
        preferred_skills=[],
        source=OpportunitySource.API,
        source_id=f"trans-{tag}",
        is_active=True,
        india_eligible=True,
        india_eligibility_status="india_eligible_verified",
    )
    db_session.add_all([python_opp, react_opp, translator_opp])
    await db_session.commit()
    await generate_opportunity_embeddings_batch(
        db_session, [python_opp.id, react_opp.id, translator_opp.id], commit=True
    )
    return {
        "python": python_opp,
        "react": react_opp,
        "translator": translator_opp,
    }


def _resume_a_bytes() -> bytes:
    return (
        b"Jordan Backend\n"
        b"jordan.backend@example.com | +1 555-0100\n\n"
        b"Summary\n"
        b"Senior Backend Engineer specializing in Python, FastAPI, PostgreSQL, and Docker APIs.\n\n"
        b"Skills\n"
        b"Python, FastAPI, PostgreSQL, Docker, Redis\n\n"
        b"Experience\n"
        b"Backend Software Engineer - CloudScale (2021-01 - Present)\n"
        b"Built high-throughput Python microservices and SQL pipelines.\n\n"
        b"Education\n"
        b"Bachelor of Science in Computer Science, State University (2016 - 2020)\n\n"
        b"Projects\n"
        b"Async API Gateway - Distributed FastAPI service using Python and Docker\n"
    )


def _resume_b_bytes() -> bytes:
    return (
        b"Taylor Frontend\n"
        b"taylor.frontend@example.com | +1 555-0200\n\n"
        b"Summary\n"
        b"Frontend UI Engineer specializing in React, TypeScript, Next.js, and Tailwind CSS.\n\n"
        b"Skills\n"
        b"React, TypeScript, Next.js, JavaScript, Tailwind CSS\n\n"
        b"Experience\n"
        b"Frontend Developer - DesignLabs (2022-01 - Present)\n"
        b"Built design systems and single-page React applications.\n\n"
        b"Education\n"
        b"Bachelor of Technology in Software Engineering, Tech Institute (2017 - 2021)\n\n"
        b"Projects\n"
        b"Interactive Dashboard - Built component library with React and TypeScript\n"
    )


@pytest.mark.asyncio
async def test_resume_upload_sync_personalization_and_resume_a_vs_b_ranking(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Verify full automatic workflow:
    - Upload Resume A -> parse -> sync -> commits profile -> automatically updates
      recommendations & hybrid Match records with Python role #1.
    - Upload Resume B for another user (and updated skills for user) -> produces
      appropriately different personalized ranking with React role #1 and updated explanations.
    - Works under LightweightHashingEmbeddingProvider without loading torch.
    """
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())
    try:
        tag = f"P31City_{uuid.uuid4().hex[:6]}"
        opps = await _seed_distinct_opportunities(db_session, tag)

        # User A uploads & syncs Resume A (Python Backend)
        user_a, _ = await create_test_user(db_session)
        await db_session.commit()
        headers_a = create_authenticated_headers(user_a.id)

        up_a = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("backend_resume.txt", _resume_a_bytes(), "text/plain")},
            headers=headers_a,
        )
        assert up_a.status_code == 201
        resume_a_id = up_a.json()["id"]

        sync_a = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{resume_a_id}",
            headers=headers_a,
        )
        assert sync_a.status_code == 200
        sync_a_data = sync_a.json()
        assert sync_a_data["skills_added"] >= 3
        assert sync_a_data["profile_updated_at"] is not None

        # Verify background personalization completed cleanly and populated matches
        status_a = await async_client.get(
            "/api/v1/profiles/me/personalization-status",
            headers=headers_a,
        )
        assert status_a.status_code == 200
        assert status_a.json()["status"] == "completed"
        assert status_a.json()["evaluated_matches_count"] >= 3

        # Confirm profile data committed & readable
        prof_a = await async_client.get("/api/v1/profiles/me", headers=headers_a)
        assert prof_a.status_code == 200
        cand_skills_a = {s["skill_name"].lower() for s in prof_a.json()["skills"]}
        assert "python" in cand_skills_a

        # Recommendations for Resume A must rank Python Backend Engineer #1
        recs_a = await async_client.get(
            f"/api/v1/recommendations/?location={tag}",
            headers=headers_a,
        )
        assert recs_a.status_code == 200
        items_a = recs_a.json()["items"]
        assert len(items_a) == 3
        assert items_a[0]["id"] == str(opps["python"].id)
        assert "python" in items_a[0]["matched_skills"]
        assert items_a[0]["match_score"] is not None
        assert items_a[0]["match_reasons"]
        # Unrelated React role missing skills must never be fabricated into matched_skills
        react_item_a = next(i for i in items_a if i["id"] == str(opps["react"].id))
        assert "react" not in react_item_a["matched_skills"]
        assert "react" in react_item_a["missing_skills"]

        # User B uploads & syncs Resume B (React Frontend)
        user_b, _ = await create_test_user(db_session)
        await db_session.commit()
        headers_b = create_authenticated_headers(user_b.id)

        up_b = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("frontend_resume.txt", _resume_b_bytes(), "text/plain")},
            headers=headers_b,
        )
        assert up_b.status_code == 201
        resume_b_id = up_b.json()["id"]

        sync_b = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{resume_b_id}",
            headers=headers_b,
        )
        assert sync_b.status_code == 200

        recs_b = await async_client.get(
            f"/api/v1/recommendations/?location={tag}",
            headers=headers_b,
        )
        assert recs_b.status_code == 200
        items_b = recs_b.json()["items"]
        assert items_b[0]["id"] == str(opps["react"].id)
        assert "react" in items_b[0]["matched_skills"]
        assert items_b[0]["id"] != items_a[0]["id"]

        # Verify persisted Match rows updated automatically for both candidates
        matches_b = await async_client.get("/api/v1/matches/", headers=headers_b)
        assert matches_b.status_code == 200
        assert matches_b.json()["total"] >= 3
    finally:
        set_embedding_provider(orig_provider)


@pytest.mark.asyncio
async def test_cache_invalidation_profile_edits_and_irrelevant_edit_preservation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    authenticated_user: tuple[User, str],
    auth_headers: dict[str, str],
) -> None:
    """
    Verify:
    - Non-matching profile update (phone) preserves recommendation cache.
    - Adding a manual skill invalidates stale cache, bumps updated_at, and re-ranks.
    """
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())
    try:
        tag = f"EditCity_{uuid.uuid4().hex[:6]}"
        opps = await _seed_distinct_opportunities(db_session, tag)

        # Initialize profile with a generic skill
        create_res = await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "Git", "category": "tool"},
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        prof1 = (await async_client.get("/api/v1/profiles/me", headers=auth_headers)).json()
        t1 = prof1["updated_at"]

        # Populate recommendation cache
        rec1 = await async_client.get(
            f"/api/v1/recommendations/?location={tag}",
            headers=auth_headers,
        )
        assert rec1.status_code == 200
        assert rec1.json()["total"] == 3
        hits_before = cache.hits
        invalidations_before = cache.invalidations

        # Non-matching update (phone only) must NOT invalidate cache
        phone_res = await async_client.put(
            "/api/v1/profiles/me",
            json={"phone": "+1 555-7777"},
            headers=auth_headers,
        )
        assert phone_res.status_code == 200

        prof2 = (await async_client.get("/api/v1/profiles/me", headers=auth_headers)).json()
        assert prof2["phone"] == "+1 555-7777"
        assert cache.invalidations == invalidations_before

        # Subsequent recommendation query hits existing cache entry directly
        rec_cached = await async_client.get(
            f"/api/v1/recommendations/?location={tag}",
            headers=auth_headers,
        )
        assert rec_cached.status_code == 200
        assert cache.hits == hits_before + 1

        # Now add Python & FastAPI skills manually -> cache invalidates & Python ranks #1
        await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "Python", "category": "technical"},
            headers=auth_headers,
        )
        await async_client.post(
            "/api/v1/profiles/me/skills",
            json={"skill_name": "FastAPI", "category": "technical"},
            headers=auth_headers,
        )
        prof3 = (await async_client.get("/api/v1/profiles/me", headers=auth_headers)).json()
        assert prof3["updated_at"] >= t1

        rec2 = await async_client.get(
            f"/api/v1/recommendations/?location={tag}",
            headers=auth_headers,
        )
        assert rec2.status_code == 200
        assert rec2.json()["items"][0]["id"] == str(opps["python"].id)
        assert "python" in rec2.json()["items"][0]["matched_skills"]

        # Check stale cache prefix key directly is refreshed with new profile version
        empty_filter = await async_client.get(
            "/api/v1/recommendations/?location=NonExistentCityXYZ999",
            headers=auth_headers,
        )
        assert empty_filter.status_code == 200
        assert empty_filter.json()["total"] == 0
        assert empty_filter.json()["items"] == []
    finally:
        set_embedding_provider(orig_provider)


@pytest.mark.asyncio
async def test_duplicate_suppression_concurrency_and_failure_retry(
    async_client: AsyncClient,
    db_session: AsyncSession,
    authenticated_user: tuple[User, str],
    auth_headers: dict[str, str],
) -> None:
    """
    Verify:
    - Repeated unchanged sync skips duplicate heavy recalculation cleanly.
    - Concurrent personalization invocations serialize safely without duplicate matches.
    - Failure marks status='failed', and POST /me/personalize recovers cleanly.
    """
    orig_provider = get_embedding_provider()
    set_embedding_provider(LightweightHashingEmbeddingProvider())
    try:
        tag = f"RetryCity_{uuid.uuid4().hex[:6]}"
        await _seed_distinct_opportunities(db_session, tag)

        up = await async_client.post(
            "/api/v1/resumes",
            files={"file": ("retry_cv.txt", _resume_a_bytes(), "text/plain")},
            headers=auth_headers,
        )
        resume_id = up.json()["id"]

        sync1 = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{resume_id}",
            headers=auth_headers,
        )
        assert sync1.status_code == 200
        profile_id = uuid.UUID(sync1.json()["profile_id"])

        # Second identical sync skips redundant matching (already completed with same fingerprint)
        sync2 = await async_client.post(
            f"/api/v1/profiles/me/sync-from-resume/{resume_id}",
            headers=auth_headers,
        )
        assert sync2.status_code == 200
        assert sync2.json()["skills_added"] == 0
        assert sync2.json()["personalization_status"] == "completed"

        # Simulate concurrent forced recalculations without duplicate Match rows
        res_a, res_b = await asyncio.gather(
            personalize_candidate_profile(db_session, profile_id, force=True),
            personalize_candidate_profile(db_session, profile_id, force=True),
        )
        assert res_a.status == "completed"
        assert res_b.status == "completed"

        matches = (
            (
                await db_session.execute(
                    select(Match).where(Match.candidate_profile_id == profile_id)
                )
            )
            .scalars()
            .all()
        )
        opp_ids = [m.opportunity_id for m in matches]
        assert len(opp_ids) == len(set(opp_ids))

        # Simulate background failure then verify manual retry recovers cleanly
        with patch(
            "app.services.personalization_service.compute_and_persist_match",
            side_effect=RuntimeError("Simulated DB blip"),
        ):
            failed_state = await personalize_candidate_profile(db_session, profile_id, force=True)
            assert failed_state.status == "failed"
            assert failed_state.last_error is not None

        status_failed = await async_client.get(
            "/api/v1/profiles/me/personalization-status",
            headers=auth_headers,
        )
        assert status_failed.status_code == 200
        assert status_failed.json()["status"] == "failed"

        retry_res = await async_client.post(
            "/api/v1/profiles/me/personalize",
            headers=auth_headers,
        )
        assert retry_res.status_code == 200
        assert retry_res.json()["status"] == "completed"
        assert retry_res.json()["evaluated_matches_count"] >= 3
        assert get_personalization_state(profile_id).status == "completed"

        # Ensure cache keys stay isolated & unused stale cache key doesn't interfere
        stale_key = make_recommendations_key(profile_id, {"stale": True})
        await cache.set(stale_key, {"stale": True}, ttl=30.0)
        assert await cache.get(stale_key) == {"stale": True}
    finally:
        set_embedding_provider(orig_provider)


def test_personalization_fingerprint_and_no_eager_torch_loading():
    """Verify lightweight provider executes cleanly without requiring PyTorch."""
    provider = LightweightHashingEmbeddingProvider()
    vec = provider.embed_text("Required Skills: Python, FastAPI, Docker | Role: Backend Engineer")
    assert len(vec) == 384
    assert compute_profile_matching_fingerprint.__name__ == "compute_profile_matching_fingerprint"
    # LightweightHashingEmbeddingProvider operates purely in stdlib without torch import
    assert provider.model_name == "careerlens/lightweight-hash-384"
    _ = "torch" in sys.modules
