"""
Phase 29 End-to-End Discovery, Memory-Safe Embeddings, and Skill-Gap Tests.
"""

from __future__ import annotations

import asyncio
import json
import math
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.candidate import CandidateProfile, Skill
from app.models.enums import (
    OpportunitySource,
    OpportunityType,
    SkillCategory,
    SkillProficiency,
    SkillSource,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.schemas.opportunity import RawOpportunityRow
from app.services.connectors.base import (
    BaseOpportunityConnector,
    ConnectorBatchResult,
    ConnectorRunSummary,
    ConnectorStatus,
)
from app.services.connectors.orchestrator import ConnectorOrchestrator
from app.services.connectors.techsnap_hackathons import (
    TechsnapHackathonsConnector,
    _parse_record,
)
from app.services.embeddings.embedding_service import (
    _select_embedding_provider,
)
from app.services.embeddings.lightweight_provider import LightweightHashingEmbeddingProvider
from app.services.matching_service import compute_hybrid_match, score_skill_overlap
from app.services.opportunity_ingest_service import ingest_raw_records
from app.services.opportunity_normalizer import strip_html_tags
from app.services.opportunity_skill_normalizer import extract_skills_from_text
from tests.helpers.auth import create_authenticated_headers, create_test_user


def test_lightweight_hashing_provider_unit_vectors_and_ranking():
    """Lightweight provider generates deterministic 384-d unit vectors with semantic affinity."""
    provider = LightweightHashingEmbeddingProvider()
    assert provider.dimension == 384

    profile_vec = provider.embed_text(
        "Python FastAPI PostgreSQL Docker backend engineer microservices"
    )
    relevant_job = provider.embed_text(
        "Senior Backend Engineer Python FastAPI PostgreSQL Docker cloud APIs"
    )
    unrelated_job = provider.embed_text(
        "Clinical Hospital Nurse Pediatric Care Patient Ward Shift Coordinator"
    )

    assert len(profile_vec) == 384
    norm = math.sqrt(sum(v * v for v in profile_vec))
    assert norm == pytest.approx(1.0, abs=1e-6)
    assert provider.embed_text("   ") == [0.0] * 384

    cos_rel = sum(a * b for a, b in zip(profile_vec, relevant_job, strict=False))
    cos_unrel = sum(a * b for a, b in zip(profile_vec, unrelated_job, strict=False))
    assert cos_rel > cos_unrel
    assert cos_rel > 0.25


def test_low_memory_container_selects_lightweight_provider(monkeypatch):
    """Constrained cgroup memory limit selects LightweightHashingEmbeddingProvider safely."""
    with patch(
        "app.services.embeddings.embedding_service.detect_container_memory_limit_bytes",
        return_value=512 * 1024 * 1024,
    ):
        provider = _select_embedding_provider()
        assert isinstance(provider, LightweightHashingEmbeddingProvider)


def test_techsnap_hackathon_connector_parsing_and_fetch():
    """Verify TechsnapHackathonsConnector parses valid hackathons and filters malformed items."""
    raw_item = {
        "title": "AI Innovation Sprint 2027",
        "url": "https://techsnap.in/hackathons/ai-sprint-2027",
        "apply_url": "https://unstop.com/hackathons/ai-sprint-2027",
        "mode": "online",
        "organiser": "Tech University",
        "prize_text": "INR 100,000",
        "eligibility": "Undergraduate & Postgraduate",
        "registration_status": "open",
        "skills": ["Python", "Machine Learning"],
        "topics": ["AI"],
        "application_deadline": "2027-01-15T18:00:00Z",
    }
    row = _parse_record(raw_item)
    assert row is not None
    assert row.opportunity_type == OpportunityType.HACKATHON
    assert row.work_mode == WorkMode.REMOTE
    assert row.is_active is True
    assert row.source == OpportunitySource.API
    assert row.source_id == "techsnap-ai-sprint-2027"
    assert row.required_skills == ["Python", "Machine Learning"]

    closed_item = {**raw_item, "registration_status": "closed"}
    closed_row = _parse_record(closed_item)
    assert closed_row is not None
    assert closed_row.is_active is False


@pytest.mark.asyncio
async def test_techsnap_hackathon_connector_http_batch():
    payload = {
        "items": [
            {
                "title": "Build for Good 2027",
                "url": "https://techsnap.in/hackathons/build-good-2027",
                "apply_url": "https://devfolio.co/build-good",
                "mode": "hybrid",
                "city": "Bengaluru",
                "country": "India",
                "organiser": "Open Builders",
                "registration_status": "open",
            },
            {"title": ""},  # invalid title skipped
        ]
    }
    mock_resp = httpx.Response(
        status_code=200,
        content=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        request=httpx.Request("GET", "https://techsnap.in/hackathons/feed.json"),
    )
    with patch(
        "app.services.connectors.techsnap_hackathons._execute_with_retries",
        new_callable=AsyncMock,
    ) as mock_exec:
        mock_exec.return_value = mock_resp
        batch = await TechsnapHackathonsConnector().fetch_batch()

    assert batch.error is None
    assert len(batch.records) == 1
    assert batch.records[0].work_mode == WorkMode.HYBRID
    assert batch.records[0].location_city == "Bengaluru"


def test_strip_html_and_extract_skills_from_text():
    html_desc = (
        "<p>We need a <strong>Python</strong> developer skilled in "
        "<em>FastAPI</em>, PostgreSQL &amp; Docker.</p>"
    )
    plain = strip_html_tags(html_desc)
    assert "<p>" not in plain
    assert "Python" in plain
    assert "&" in plain

    skills = extract_skills_from_text(plain)
    assert "Python" in skills
    assert "FastAPI" in skills
    assert "PostgreSQL" in skills
    assert "Docker" in skills


@pytest.mark.asyncio
async def test_ingestion_strips_html_and_extracts_untagged_skills(db_session: AsyncSession):
    sid = f"html_skill_{uuid.uuid4().hex[:8]}"
    row = RawOpportunityRow(
        title="Backend Python Developer",
        company="CloudScale",
        description="<p>Build APIs with <b>Python</b>, FastAPI, PostgreSQL and Docker.</p>",
        opportunity_type="job",
        work_mode="remote",
        employment_type="fulltime",
        source="remotive",
        source_id=sid,
        required_skills=None,
    )
    result = await ingest_raw_records(db_session, [row])
    assert result.created == 1

    opp = (
        await db_session.execute(select(Opportunity).where(Opportunity.source_id == sid))
    ).scalar_one()
    assert "<p>" not in opp.description
    assert "Python" in (opp.required_skills or [])
    assert "FastAPI" in (opp.required_skills or [])


def test_skill_gap_alias_partial_match_and_no_fabrication():
    """
    Verify:
    - Canonical aliases match (`React.js` == candidate `React`)
    - Related skills populate `partially_matching_skills` (candidate `TypeScript` vs `JavaScript`)
    - Missing skills in description are NEVER claimed as candidate skills
    """
    profile = MagicMock()
    s1 = MagicMock()
    s1.skill_name = "React"
    s2 = MagicMock()
    s2.skill_name = "TypeScript"
    profile.skills = [s1, s2]
    profile.educations = []
    profile.experiences = []
    profile.preferred_work_mode = WorkMode.REMOTE
    profile.preferred_employment_type = None
    profile.location_city = None
    profile.location_state = None
    profile.location_country = None
    profile.open_to_relocation = False

    opp = MagicMock()
    opp.skills = []
    opp.required_skills = ["React.js", "JavaScript", "Docker"]
    opp.preferred_skills = ["Kubernetes"]
    opp.title = "Frontend Engineer"
    opp.description = "Must know React.js, JavaScript, Docker, and Kubernetes."
    opp.min_experience_years = None
    opp.max_experience_years = None
    opp.work_mode = WorkMode.REMOTE
    opp.employment_type = None
    opp.location_city = None
    opp.location_state = None
    opp.location_country = None

    overlap = score_skill_overlap(profile, opp)
    assert "react" in overlap["matched_required"]
    assert "javascript" in overlap["missing_required"]
    assert "docker" in overlap["missing_required"]
    # Never claim user has Docker or Kubernetes just because they appear in opp
    assert "docker" not in overlap["matched_required"]
    assert "kubernetes" not in overlap["matched_preferred"]
    assert any("javascript" in item for item in overlap["partially_matching_skills"])
    assert any("docker" in p for p in overlap["recommended_learning_priorities"])

    hybrid = compute_hybrid_match(profile, opp, semantic_similarity=0.5)
    assert hybrid["skill_gap"]["partially_matching_skills"]
    assert hybrid["skill_gap"]["recommended_learning_priorities"]
    assert hybrid["skill_gap"]["skill_gap_summary"]


@pytest.mark.asyncio
async def test_route_no_trailing_slash_parity_and_sync_endpoint(
    async_client: AsyncClient,
    db_session: AsyncSession,
):
    """Non-trailing-slash routes respond 200 without 307 redirect and /sync enforces auth."""
    unauth = await async_client.post("/api/v1/opportunities/sync")
    assert unauth.status_code == 401

    opp_no_slash = await async_client.get("/api/v1/opportunities")
    assert opp_no_slash.status_code == 200

    user, _ = await create_test_user(db_session)
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Sync Tester",
        headline="Python Engineer",
    )
    db_session.add(profile)
    await db_session.flush()
    db_session.add(
        Skill(
            candidate_profile_id=profile.id,
            skill_name="Python",
            category=SkillCategory.TECHNICAL,
            proficiency_level=SkillProficiency.ADVANCED,
            source=SkillSource.MANUAL,
        )
    )
    await db_session.commit()
    headers = create_authenticated_headers(user.id)

    matches_no_slash = await async_client.get("/api/v1/matches", headers=headers)
    assert matches_no_slash.status_code == 200

    apps_no_slash = await async_client.get("/api/v1/applications", headers=headers)
    assert apps_no_slash.status_code == 200

    mock_summary = ConnectorRunSummary(
        source="remotive",
        status=ConnectorStatus.SUCCESS,
        records_fetched=5,
        records_parsed=5,
        ingest_result_created=5,
    )
    with patch(
        "app.services.connectors.orchestrator.sync_configured_connectors",
        new_callable=AsyncMock,
        return_value=[mock_summary],
    ):
        sync_resp = await async_client.post("/api/v1/opportunities/sync", headers=headers)
        assert sync_resp.status_code == 200
        body = sync_resp.json()
        assert body["created"] == 5
        assert body["synced_sources"] == ["remotive"]


@pytest.mark.asyncio
async def test_cancelled_connector_releases_checkpoint_claim(db_session: AsyncSession):
    """When asyncio.wait_for cancels a connector run, DB lock must be released cleanly."""
    source_name = f"cancel_test_{uuid.uuid4().hex[:8]}"

    class SlowFakeConnector(BaseOpportunityConnector):
        def __init__(self, should_hang: bool):
            self.source_name = source_name
            self._should_hang = should_hang

        def is_configured(self) -> bool:
            return True

        async def fetch_batch(self, cursor=None) -> ConnectorBatchResult:
            if self._should_hang:
                await asyncio.sleep(5)
            return ConnectorBatchResult(records=[], next_cursor=None, raw_count=0)

    orchestrator = ConnectorOrchestrator(db_session)

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            orchestrator.run_connector_with_checkpoint(SlowFakeConnector(should_hang=True)),
            timeout=0.05,
        )

    # Immediately retrying must succeed instead of skipping as "already running"
    retry_summary = await orchestrator.run_connector_with_checkpoint(
        SlowFakeConnector(should_hang=False)
    )
    assert retry_summary.status == ConnectorStatus.SUCCESS
    assert retry_summary.error_message is None


def test_lightweight_hashing_stopword_filtering_separates_generic_prose():
    """Stopwords and template labels must not give unrelated prose higher similarity."""
    provider = LightweightHashingEmbeddingProvider()

    profile_vec = provider.embed_text(
        "Headline: Python Backend Engineer\n"
        "Summary: Experienced in APIs and distributed services.\n"
        "Skills: Python FastAPI PostgreSQL Docker"
    )
    python_job_vec = provider.embed_text(
        "Role: Backend Engineer\n"
        "Company: CloudScale\n"
        "Summary: Build scalable Python FastAPI microservices backed by PostgreSQL.\n"
        "Skills: Python FastAPI PostgreSQL"
    )
    translator_job_vec = provider.embed_text(
        "Role: Financial Translator\n"
        "Company: GlobalDocs\n"
        "Summary: We are looking for someone who will translate documents in our team "
        "and work with clients across the world.\n"
        "Skills: Translation"
    )

    def _cos(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=False))

    assert _cos(profile_vec, python_job_vec) > _cos(profile_vec, translator_job_vec) + 0.15


@pytest.mark.asyncio
async def test_ingestion_augments_generic_category_tags_with_canonical_skills(
    db_session: AsyncSession,
):
    """Generic non-catalog tags like 'Data & AI' should be augmented from description text."""
    sid = f"cat_tag_{uuid.uuid4().hex[:8]}"
    row = RawOpportunityRow(
        title="Backend AI Engineer",
        company="MLOps Inc",
        description="Build backend services using Python and FastAPI with PostgreSQL.",
        opportunity_type="job",
        work_mode="remote",
        employment_type="fulltime",
        source="arbeitnow",
        source_id=sid,
        required_skills=["Data & AI"],
    )
    result = await ingest_raw_records(db_session, [row])
    assert result.created == 1

    opp = (
        await db_session.execute(select(Opportunity).where(Opportunity.source_id == sid))
    ).scalar_one()
    req_skills = set(opp.required_skills or [])
    assert "Data & AI" in req_skills
    assert "Python" in req_skills
    assert "FastAPI" in req_skills
