"""
Phase 38 Tests: India Residency & Geographic Eligibility Classification,
Ingestion, Discovery Filtering, Recommendations, Batch Matching, and Related Opportunities.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.candidate import CandidateProfile, Skill
from app.models.enums import (
    EmploymentType,
    IndiaEligibilityStatus,
    SkillCategory,
    SkillProficiency,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.models.user import User
from app.schemas.opportunity import RawOpportunityRow
from app.services.connectors.arbeitnow import _parse_record as arbeitnow_parse_record
from app.services.connectors.codeforces import _parse_record as codeforces_parse_record
from app.services.connectors.remoteok import _parse_record as remoteok_parse_record
from app.services.connectors.remotive import _parse_record as remotive_parse_record
from app.services.connectors.techsnap_hackathons import _parse_record as techsnap_parse_record
from app.services.connectors.usajobs import _parse_job_item as usajobs_parse_record
from app.services.india_eligibility_classifier import (
    classify_india_eligibility,
    classify_raw_opportunity,
)
from app.services.opportunity_ingest_service import ingest_raw_records
from tests.helpers.auth import create_authenticated_headers


class TestIndiaEligibilityClassifier:
    """Pure unit tests for India residency & geographic eligibility rules."""

    def test_indian_company_and_city_verified_india_eligible(self) -> None:
        res = classify_india_eligibility(
            title="Backend Software Engineer",
            description="Join our engineering hub in Bengaluru building fintech APIs.",
            work_mode=WorkMode.HYBRID,
            location_city="Bengaluru",
            location_state="Karnataka",
            location_country="India",
        )
        assert res.india_eligible is True
        assert res.india_eligibility_status == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED
        assert "IN" in res.eligible_countries
        assert res.remote_scope == "onsite_or_hybrid"

    def test_international_company_recruiting_in_india_is_included(self) -> None:
        # Company HQ (e.g. Stripe / Atlassian US/AU) must never block an India vacancy
        res = classify_india_eligibility(
            title="Staff Infrastructure Engineer",
            description=(
                "Global payments company headquartered in San Francisco, "
                "hiring in Hyderabad, India."
            ),
            work_mode=WorkMode.ONSITE,
            location_city="Hyderabad",
            location_country="India",
        )
        assert res.india_eligible is True
        assert res.india_eligibility_status == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED
        assert "IN" in res.eligible_countries

    def test_remote_explicitly_open_to_india_is_verified(self) -> None:
        res = classify_india_eligibility(
            title="Full Stack Developer",
            description="Remote role open to candidates residing in India.",
            work_mode=WorkMode.REMOTE,
            location_country="India",
        )
        assert res.india_eligible is True
        assert res.india_eligibility_status == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED
        assert res.remote_scope == "india"

    def test_worldwide_remote_is_verified_india_eligible(self) -> None:
        res = classify_india_eligibility(
            title="Distributed Systems Engineer",
            description="100% remote position hiring worldwide.",
            work_mode=WorkMode.REMOTE,
            location_country="Worldwide",
        )
        assert res.india_eligible is True
        assert res.india_eligibility_status == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED
        assert "GLOBAL" in res.eligible_countries
        assert res.remote_scope == "global"

    def test_bare_remote_never_inferred_as_india_eligible(self) -> None:
        res = classify_india_eligibility(
            title="Python Backend Engineer",
            description="Looking for a remote developer to build microservices.",
            work_mode=WorkMode.REMOTE,
            location_city="Remote",
            location_country=None,
        )
        assert res.india_eligible is False
        assert res.india_eligibility_status == IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN
        assert res.remote_scope == "unspecified"

    def test_foreign_country_restrictions_marked_ineligible(self) -> None:
        us_only = classify_india_eligibility(
            title="Cloud Architect",
            description=(
                "Remote role. Anywhere in the USA. Must be authorized to work in United States."
            ),
            work_mode=WorkMode.REMOTE,
            location_country="USA Only",
        )
        assert us_only.india_eligible is False
        assert us_only.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

        uk_only = classify_india_eligibility(
            title="Product Engineer",
            description="Right to work in the United Kingdom required.",
            work_mode=WorkMode.HYBRID,
            location_city="London",
            location_country="United Kingdom",
        )
        assert uk_only.india_eligible is False
        assert uk_only.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

        poland_only = classify_india_eligibility(
            title="Platform Engineer",
            description="Based in Warsaw, Poland.",
            work_mode=WorkMode.REMOTE,
            location_city="Warsaw",
            location_country="Poland",
        )
        assert poland_only.india_eligible is False
        assert (
            poland_only.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED
        )

    def test_avoids_indiana_and_delhi_canada_false_positives(self) -> None:
        indiana = classify_india_eligibility(
            title="Systems Analyst",
            description="On-site role in Indiana.",
            work_mode=WorkMode.ONSITE,
            location_city="Indianapolis",
            location_state="IN",
            location_country="USA",
        )
        assert indiana.india_eligible is False
        assert indiana.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

        delhi_ca = classify_india_eligibility(
            title="Operations Lead",
            description="Full-time position in Delhi, Ontario.",
            work_mode=WorkMode.ONSITE,
            location_city="Delhi",
            location_state="Ontario",
            location_country="Canada",
        )
        assert delhi_ca.india_eligible is False
        assert delhi_ca.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

    def test_explicit_india_exclusion_overrides_remote_or_multi_country(self) -> None:
        excluded = classify_india_eligibility(
            title="Remote Support Engineer",
            description="Hiring worldwide, excluding India due to entity limitations.",
            work_mode=WorkMode.REMOTE,
            location_country="Worldwide",
        )
        assert excluded.india_eligible is False
        assert excluded.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED
        assert "IN" in excluded.excluded_countries


class TestConnectorEligibilityClassification:
    """Verify connector metadata preservation & non-fabrication rules."""

    def test_remoteok_empty_location_stays_unknown_never_worldwide(self) -> None:
        raw = remoteok_parse_record(
            {
                "id": "ro-empty-1",
                "position": "Staff Go Engineer",
                "company": "Distributed Co",
                "description": "Build Go microservices.",
                "location": "",
                "tags": ["go", "kubernetes"],
                "url": "https://remoteok.com/remote-jobs/ro-empty-1",
            }
        )
        assert raw is not None
        assert raw.location_country is None
        res = classify_raw_opportunity(raw)
        assert res.india_eligible is False
        assert res.india_eligibility_status == IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN

    def test_remotive_india_worldwide_vs_usa_only(self) -> None:
        india_raw = remotive_parse_record(
            {
                "id": 9001,
                "title": "Senior Python Developer",
                "company_name": "GlobalTech",
                "description": "<p>Remote engineering role.</p>",
                "candidate_required_location": "USA, India",
                "url": "https://remotive.com/remote-jobs/9001",
            }
        )
        usa_raw = remotive_parse_record(
            {
                "id": 9002,
                "title": "Senior Python Developer",
                "company_name": "USOnlyCorp",
                "description": "<p>Remote engineering role.</p>",
                "candidate_required_location": "USA Only",
                "url": "https://remotive.com/remote-jobs/9002",
            }
        )
        assert india_raw is not None and usa_raw is not None
        assert classify_raw_opportunity(india_raw).india_eligible is True
        usa_res = classify_raw_opportunity(usa_raw)
        assert usa_res.india_eligible is False
        assert usa_res.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

    def test_arbeitnow_europe_vs_india(self) -> None:
        de_raw = arbeitnow_parse_record(
            {
                "slug": "de-backend-1",
                "title": "Backend Engineer",
                "company_name": "Berlin GmbH",
                "description": "Build APIs.",
                "remote": True,
                "location": "Berlin, Germany",
                "url": "https://www.arbeitnow.com/jobs/de-backend-1",
            }
        )
        assert de_raw is not None
        de_res = classify_raw_opportunity(de_raw)
        assert de_res.india_eligible is False
        assert de_res.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

    def test_usajobs_marked_india_ineligible(self) -> None:
        raw = usajobs_parse_record(
            {
                "MatchedObjectId": "99999",
                "MatchedObjectDescriptor": {
                    "PositionTitle": "IT Specialist",
                    "DepartmentName": "Department of Energy",
                    "PositionURI": "https://www.usajobs.gov/job/99999",
                    "PositionLocation": [{"CityName": "Austin", "CountryCode": "United States"}],
                    "UserArea": {
                        "Details": {"JobSummary": "Federal role", "TeleworkEligible": True}
                    },
                },
            }
        )
        assert raw is not None
        res = classify_raw_opportunity(raw)
        assert res.india_eligible is False
        assert res.india_eligibility_status == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED

    def test_codeforces_global_vs_regional_contest(self) -> None:
        cf_global = codeforces_parse_record(
            {"id": 2100, "name": "Codeforces Round 1010 (Div. 2)", "phase": "BEFORE", "type": "CF"}
        )
        cf_regional = codeforces_parse_record(
            {
                "id": 2101,
                "name": "Egyptian Collegiate Programming Contest",
                "phase": "BEFORE",
                "type": "ICPC",
            }
        )
        assert cf_global is not None and cf_regional is not None
        assert classify_raw_opportunity(cf_global).india_eligible is True
        assert classify_raw_opportunity(cf_regional).india_eligible is False

    def test_techsnap_hackathon_india_and_global_vs_restricted(self) -> None:
        in_hack = techsnap_parse_record(
            {
                "title": "Smart India AI Hack",
                "organiser": "Devfolio",
                "mode": "online",
                "country": "India",
                "eligibility": "Open to students in India",
                "url": "https://devfolio.co/smart-india-ai-hack",
                "registration_status": "open",
            }
        )
        us_hack = techsnap_parse_record(
            {
                "title": "US Civic Hack",
                "organiser": "CivicLab",
                "mode": "online",
                "country": "United States",
                "eligibility": "US residents only",
                "url": "https://devpost.com/us-civic-hack",
                "registration_status": "open",
            }
        )
        assert in_hack is not None and us_hack is not None
        assert classify_raw_opportunity(in_hack).india_eligible is True
        assert classify_raw_opportunity(us_hack).india_eligible is False


@pytest.mark.asyncio
async def test_ingest_and_discovery_recommendations_related_filter_india_only(
    async_client: AsyncClient,
    db_session: AsyncSession,
    authenticated_user: tuple[User, str],
) -> None:
    """
    End-to-end verification across ingestion, discovery (/opportunities/),
    search, recommendations (/recommendations/), batch evaluation (/matches/evaluate),
    and related opportunities (/opportunities/{id}/related).
    """
    user, _ = authenticated_user
    headers = create_authenticated_headers(user.id)
    tag = uuid.uuid4().hex[:8]

    # Create candidate profile with verified Python + FastAPI skills in Bengaluru, India
    profile = CandidateProfile(
        user_id=user.id,
        full_name="Aarav Sharma",
        headline="Backend Python Engineer",
        summary="Experienced building Python, FastAPI, PostgreSQL microservices.",
        location_city="Bengaluru",
        location_country="India",
        preferred_work_mode=WorkMode.REMOTE,
        preferred_employment_type=EmploymentType.FULLTIME,
    )
    db_session.add(profile)
    await db_session.flush()
    db_session.add_all(
        [
            Skill(
                candidate_profile_id=profile.id,
                skill_name="Python",
                category=SkillCategory.TECHNICAL,
                proficiency_level=SkillProficiency.ADVANCED,
            ),
            Skill(
                candidate_profile_id=profile.id,
                skill_name="FastAPI",
                category=SkillCategory.TECHNICAL,
                proficiency_level=SkillProficiency.ADVANCED,
            ),
        ]
    )
    await db_session.commit()

    # Ingest 5 records covering all 3 classification outcomes
    raw_rows = [
        RawOpportunityRow(
            title=f"Python FastAPI Engineer {tag}",
            company="Razorpay Tech",
            description="Build scalable Python FastAPI backend services in Bengaluru.",
            opportunity_type="job",
            employment_type="fulltime",
            work_mode="hybrid",
            location_city="Bengaluru",
            location_country="India",
            required_skills=["Python", "FastAPI"],
            source="manual",
            source_id=f"p38-in-{tag}",
        ),
        RawOpportunityRow(
            title=f"Backend Intern Global {tag}",
            company="GitLab Global",
            description="Worldwide remote Python internship open globally.",
            opportunity_type="internship",
            employment_type="internship",
            work_mode="remote",
            location_country="Worldwide",
            required_skills=["Python"],
            source="manual",
            source_id=f"p38-glob-{tag}",
        ),
        RawOpportunityRow(
            title=f"Python Engineer US Only {tag}",
            company="US Gov Contractor",
            description="Must reside in United States. US citizens only.",
            opportunity_type="job",
            employment_type="fulltime",
            work_mode="remote",
            location_country="USA Only",
            required_skills=["Python", "FastAPI"],
            source="manual",
            source_id=f"p38-us-{tag}",
        ),
        RawOpportunityRow(
            title=f"Bare Remote Python Role {tag}",
            company="Mystery Corp",
            description="Join our remote Python engineering team.",
            opportunity_type="job",
            employment_type="fulltime",
            work_mode="remote",
            location_city="Remote",
            required_skills=["Python", "FastAPI"],
            source="manual",
            source_id=f"p38-unk-{tag}",
        ),
        RawOpportunityRow(
            title=f"India CodeFest Contest {tag}",
            company="Codeforces",
            description="Codeforces contest open worldwide.",
            opportunity_type="coding_contest",
            employment_type="any",
            work_mode="remote",
            source="codeforces",
            source_id=f"p38-cf-{tag}",
        ),
    ]

    ingest_res = await ingest_raw_records(db_session, raw_rows)
    assert ingest_res.created == 5
    assert ingest_res.errors == []

    # Verify DB fields were populated
    stmt = select(Opportunity).where(Opportunity.title.ilike(f"%{tag}%"))
    persisted = {opp.source_id: opp for opp in (await db_session.execute(stmt)).scalars().all()}
    assert persisted[f"p38-in-{tag}"].india_eligible is True
    assert (
        persisted[f"p38-in-{tag}"].india_eligibility_status
        == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED.value
    )
    assert persisted[f"p38-us-{tag}"].india_eligible is False
    assert (
        persisted[f"p38-us-{tag}"].india_eligibility_status
        == IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED.value
    )
    assert persisted[f"p38-unk-{tag}"].india_eligible is False
    assert (
        persisted[f"p38-unk-{tag}"].india_eligibility_status
        == IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN.value
    )

    # 1. Default Discovery & Keyword Search returns ONLY India-eligible verified roles
    list_res = await async_client.get(f"/api/v1/opportunities/?keyword={tag}&page_size=20")
    assert list_res.status_code == 200
    list_ids = {item["source_id"] for item in list_res.json()["items"]}
    assert list_ids == {f"p38-in-{tag}", f"p38-glob-{tag}", f"p38-cf-{tag}"}

    # 2. Unverified scope allows inspecting bare remote listings cleanly without foreign-only roles
    unverified_res = await async_client.get(
        f"/api/v1/opportunities/?keyword={tag}&eligibility_scope=unverified_only&page_size=20"
    )
    assert unverified_res.status_code == 200
    unverified_ids = {item["source_id"] for item in unverified_res.json()["items"]}
    assert unverified_ids == {f"p38-unk-{tag}"}

    # 3. Default Recommendations evaluate 7-factor/semantic match ONLY over India-eligible roles
    all_rec_items = []
    rec_page = 1
    while True:
        rec_res = await async_client.get(
            f"/api/v1/recommendations/?page={rec_page}&page_size=100",
            headers=headers,
        )
        assert rec_res.status_code == 200
        rec_body = rec_res.json()
        all_rec_items.extend(rec_body["items"])
        if rec_page >= (rec_body.get("total_pages") or 1) or not rec_body["items"]:
            break
        rec_page += 1
    rec_items = [item for item in all_rec_items if tag in item["title"]]
    rec_source_ids = {item["source_id"] for item in rec_items}
    assert f"p38-us-{tag}" not in rec_source_ids
    assert f"p38-unk-{tag}" not in rec_source_ids
    assert f"p38-in-{tag}" in rec_source_ids
    assert f"p38-glob-{tag}" in rec_source_ids

    # 4. Detail page returns metadata + warning fields; /related returns ONLY India-eligible roles
    us_opp_id = persisted[f"p38-us-{tag}"].id
    detail_res = await async_client.get(f"/api/v1/opportunities/{us_opp_id}")
    assert detail_res.status_code == 200
    assert detail_res.json()["india_eligible"] is False
    assert detail_res.json()["india_eligibility_status"] == "india_ineligible_verified"

    related_res = await async_client.get(f"/api/v1/opportunities/{us_opp_id}/related?limit=10")
    assert related_res.status_code == 200
    related_items = related_res.json()
    assert len(related_items) > 0
    assert all(item["india_eligible"] is True for item in related_items)
    assert all(item["source_id"] != f"p38-us-{tag}" for item in related_items)
    assert all(item["source_id"] != f"p38-unk-{tag}" for item in related_items)

    # 5. Batch evaluate matches never includes foreign-only or unverified records
    eval_res = await async_client.post(
        "/api/v1/matches/evaluate",
        json={"limit": 50},
        headers=headers,
    )
    assert eval_res.status_code == 200
    evaluated_ids = {item["opportunity_id"] for item in eval_res.json()["items"]}
    assert str(us_opp_id) not in evaluated_ids
    assert str(persisted[f"p38-unk-{tag}"].id) not in evaluated_ids
