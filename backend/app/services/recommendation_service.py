"""
Recommendation service module for Phase 17 Semantic Retrieval.
Orchestrates authenticated candidate profile resolution, embedding freshness verification,
and pgvector cosine distance retrieval across active opportunities.
"""

import logging
import math
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import cache, make_recommendations_key
from app.core.config import settings
from app.models.enums import (
    EligibilityStatus,
    EmploymentType,
    IndiaEligibilityScope,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity
from app.schemas.opportunity import OpportunityResponse
from app.schemas.recommendation import (
    RecommendationListResponse,
    SemanticOpportunityItem,
)
from app.services.embeddings import (
    generate_candidate_profile_embedding,
    generate_opportunity_embeddings_batch,
    is_candidate_embedding_stale,
)
from app.services.embeddings.text_normalizer import build_candidate_embedding_text
from app.services.india_eligibility_classifier import build_india_eligibility_clauses
from app.services.matching_service import compute_hybrid_match
from app.services.opportunity_skill_normalizer import normalize_skill_name
from app.services.personalization_service import (
    compute_profile_matching_fingerprint,
    get_personalization_state,
)
from app.services.profile_service import get_profile_by_user_id

if TYPE_CHECKING:
    from app.models.user import User

logger = logging.getLogger(__name__)

# One-time cutoff so existing live API opportunities receive skill-weighted 384-d vectors.
_PHASE31_EMBED_REFRESH_AT = datetime(2026, 12, 16, 15, 25, tzinfo=UTC)

_TITLE_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "for",
        "in",
        "m",
        "f",
        "d",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
        "remote",
        "hybrid",
        "onsite",
        "senior",
        "sr",
        "junior",
        "jr",
        "lead",
        "staff",
        "principal",
        "associate",
        "intern",
        "internship",
        "german",
        "french",
        "spanish",
        "english",
        "speaking",
        "engineer",
        "developer",
        "specialist",
    }
)


def _domain_tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    tokens = re.findall(r"[a-z0-9][a-z0-9+#.-]*", text.lower())
    return {t for t in tokens if len(t) >= 2 and t not in _TITLE_STOPWORDS}


async def get_semantic_recommendations(
    db: AsyncSession,
    user: "User",
    page: int = 1,
    page_size: int = 20,
    opportunity_type: OpportunityType | None = None,
    work_mode: WorkMode | None = None,
    employment_type: EmploymentType | None = None,
    location: str | None = None,
    india_only: bool = True,
    eligibility_scope: IndiaEligibilityScope | None = None,
) -> RecommendationListResponse:
    """
    Retrieve active opportunities ordered by raw cosine similarity to the candidate's profile.

    Enforces:
    - User ownership and mandatory profile existence.
    - Content sufficiency verification before embedding calculation.
    - On-demand embedding generation for missing or stale profiles.
    - Preservation of previous valid vectors if on-demand regeneration fails.
    - Exclusion of inactive opportunities and opportunities with NULL vectors.
    - Deterministic tie-breaking on identical similarity scores.
    """
    # 1. Resolve candidate profile for authenticated user
    profile = await get_profile_by_user_id(db, user.id, eager_load=True)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "Candidate profile not found. Please create a profile before "
                "requesting recommendations."
            ),
        )

    # 2. Check profile text sufficiency
    profile_text = build_candidate_embedding_text(
        profile,
        skills=profile.skills,
        experiences=profile.experiences,
        educations=profile.educations,
        projects=profile.projects,
        certifications=profile.certifications,
    )
    has_content = bool(profile_text.strip())

    # 3. Check embedding existence and freshness
    candidate_vector = profile.profile_embedding
    is_stale = is_candidate_embedding_stale(
        profile,
        skills=profile.skills,
        educations=profile.educations,
        experiences=profile.experiences,
        projects=profile.projects,
        certifications=profile.certifications,
    )

    if candidate_vector is None or is_stale:
        if has_content:
            new_vector = await generate_candidate_profile_embedding(db, profile.id, commit=True)
            if new_vector is not None:
                candidate_vector = new_vector
            elif candidate_vector is not None and any(x != 0.0 for x in candidate_vector):
                # Preservation semantics: fall back to previous valid vector if regeneration fails
                logger.warning(
                    "Embedding regeneration failed for candidate %s; using existing vector",
                    profile.id,
                )
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Candidate profile embedding could not be generated. "
                        "Please verify your profile details."
                    ),
                )
        else:
            # Profile has no content
            if candidate_vector is not None and any(x != 0.0 for x in candidate_vector):
                # Use existing vector if available
                pass
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Candidate profile has insufficient content for recommendations. "
                        "Please add skills, experience, or headline to your profile."
                    ),
                )

    if not candidate_vector or all(x == 0.0 for x in candidate_vector):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Candidate profile has insufficient content for recommendations. "
                "Please add skills, experience, or headline to your profile."
            ),
        )

    # 4. Check cache with candidate profile isolation + version fingerprint
    profile_fingerprint = compute_profile_matching_fingerprint(profile)
    p_state = get_personalization_state(profile.id)
    effective_status = p_state.status if p_state.status != "idle" else "completed"

    effective_scope = eligibility_scope or (
        IndiaEligibilityScope.INDIA_ELIGIBLE_ONLY if india_only else IndiaEligibilityScope.ALL
    )

    cache_params = {
        "page": page,
        "page_size": page_size,
        "opportunity_type": opportunity_type.value if opportunity_type else None,
        "work_mode": work_mode.value if work_mode else None,
        "employment_type": employment_type.value if employment_type else None,
        "location": location.strip() if location else None,
        "eligibility_scope": effective_scope.value,
        "profile_fingerprint": profile_fingerprint,
    }
    cache_key = make_recommendations_key(profile.id, cache_params)
    cached_recom = await cache.get(cache_key)
    if cached_recom is not None and cached_recom.total > 0:
        return cached_recom

    # Auto-seed from configured public connectors & refresh stale embeddings on live hosts
    if settings.ENVIRONMENT.lower() != "test":
        from app.services.connectors.orchestrator import sync_configured_connectors

        sync_summaries = await sync_configured_connectors(db, only_if_empty=True)
        if any(s.ingest_result_created > 0 for s in sync_summaries):
            await cache.invalidate_prefix("opp:list")
            await cache.invalidate_prefix("recom:")

        missing_or_old_stmt = (
            select(Opportunity.id)
            .where(
                Opportunity.is_active.is_(True),
                or_(
                    Opportunity.job_embedding.is_(None),
                    (Opportunity.source == OpportunitySource.API)
                    & (
                        Opportunity.embedding_updated_at.is_(None)
                        | (Opportunity.embedding_updated_at < _PHASE31_EMBED_REFRESH_AT)
                    ),
                ),
            )
            .limit(600)
        )
        refresh_ids = list((await db.execute(missing_or_old_stmt)).scalars().all())
        if refresh_ids:
            await generate_opportunity_embeddings_batch(db, refresh_ids, commit=True)

    # 5. Construct SQL filters
    filters = [
        Opportunity.is_active.is_(True),
        Opportunity.job_embedding.is_not(None),
        *build_india_eligibility_clauses(
            Opportunity,
            india_only=india_only,
            eligibility_scope=effective_scope,
        ),
    ]

    if opportunity_type is not None:
        filters.append(Opportunity.opportunity_type == opportunity_type)

    if work_mode is not None:
        filters.append(Opportunity.work_mode == work_mode)

    if employment_type is not None:
        filters.append(Opportunity.employment_type == employment_type)

    if location and location.strip():
        loc_term = f"%{location.strip()}%"
        filters.append(
            or_(
                Opportunity.location_city.ilike(loc_term),
                Opportunity.location_state.ilike(loc_term),
                Opportunity.location_country.ilike(loc_term),
                Opportunity.work_location.ilike(loc_term),
            )
        )

    # 5. Count eligible opportunities
    count_stmt = select(func.count(Opportunity.id)).where(*filters)
    total_res = await db.execute(count_stmt)
    total = total_res.scalar() or 0
    total_pages = math.ceil(total / page_size) if total > 0 else 0

    if total == 0:
        return RecommendationListResponse(
            items=[],
            total=0,
            page=page,
            page_size=page_size,
            total_pages=0,
            profile_updated_at=profile.updated_at,
            personalization_status=effective_status,
        )

    # 6. Query opportunities ordered by cosine distance with deterministic tie-breaking
    distance_expr = Opportunity.job_embedding.cosine_distance(candidate_vector)
    offset = (page - 1) * page_size
    has_verified_skills = bool(profile.skills)

    base_stmt = (
        select(Opportunity, distance_expr.label("distance"))
        .options(selectinload(Opportunity.skills))
        .where(*filters)
        .order_by(
            distance_expr.asc(),
            Opportunity.posted_date.desc().nulls_last(),
            Opportunity.created_at.desc(),
            Opportunity.id.asc(),
        )
    )

    if has_verified_skills:
        # Evaluate top semantic window in Python so verified skills & preferences personalize order
        pool_limit = min(max(total, page * page_size, 300), 800)
        rows = (await db.execute(base_stmt.limit(pool_limit))).all()
    else:
        # Preserve strict pure vector cosine pagination when candidate has no skills
        rows = (await db.execute(base_stmt.offset(offset).limit(page_size))).all()

    project_techs = {
        normalize_skill_name(str(t)).lower()
        for proj in (profile.projects or [])
        for t in (getattr(proj, "technologies", None) or [])
        if t
    }
    candidate_role_tokens = _domain_tokens(getattr(profile, "headline", None))
    for exp in profile.experiences or []:
        candidate_role_tokens |= _domain_tokens(getattr(exp, "title", None))
    if not candidate_role_tokens:
        candidate_role_tokens = _domain_tokens(getattr(profile, "summary", None))

    scored_entries: list[
        tuple[tuple[int, int, int, int, float, float, int, float], SemanticOpportunityItem]
    ] = []
    for opp, dist in rows:
        # Raw cosine similarity = 1.0 - cosine_distance, bounded strictly within [-1.0, 1.0]
        raw_similarity = round(max(-1.0, min(1.0, 1.0 - float(dist))), 4)
        hybrid = compute_hybrid_match(profile, opp, semantic_similarity=raw_similarity)
        gap = hybrid["skill_gap"]
        matched_skills = sorted(
            set(gap["matched_required_skills"] + gap["matched_preferred_skills"])
        )
        missing_skills = list(gap["missing_required_skills"])
        partially_matching = list(gap.get("partially_matching_skills", []))
        reasons = list(hybrid["explanation"].get("strengths", []))

        # Surface matching project technologies honestly without fabricating Skill rows
        opp_all_reqs = {s.lower() for s in (matched_skills + missing_skills)}
        shared_proj_techs = sorted(project_techs & opp_all_reqs)
        if shared_proj_techs and not any("project" in r.lower() for r in reasons):
            reasons.append(f"Project experience using {', '.join(shared_proj_techs[:3])}")

        opp_title_tokens = _domain_tokens(opp.title)
        title_overlap_count = len(candidate_role_tokens & opp_title_tokens)
        if title_overlap_count > 0 and not matched_skills:
            reasons.append(f"Role domain overlap: {opp.title}")

        if not reasons:
            if opp.opportunity_type == OpportunityType.CODING_CONTEST:
                reasons.append("Competitive programming contest; open across languages")
            else:
                reasons.append("Matched by profile semantic similarity")

        has_opp_skills = bool(
            matched_skills
            or missing_skills
            or gap.get("matched_preferred_skills")
            or gap.get("missing_preferred_skills")
        )
        has_any_overlap = bool(matched_skills or shared_proj_techs)

        display_score = hybrid["final_score"]
        if has_verified_skills and not has_opp_skills:
            # Neutralize zero-requirement 1.0 skill bonus so un-skilled feeds do not inflate above
            # genuinely skill-matched engineering opportunities.
            display_score = round(max(0.0, hybrid["final_score"] - 0.15), 4)

        effective_score = display_score
        if (
            has_verified_skills
            and has_opp_skills
            and not has_any_overlap
            and not partially_matching
        ):
            effective_score = round(max(0.0, display_score - 0.12), 4)

        total_reqs = max(len(matched_skills) + len(missing_skills), 1)
        precision_ratio = round(len(matched_skills) / total_reqs, 4) if has_opp_skills else 0.0
        is_eligible_or_partial = (
            1 if hybrid["eligibility_status"] != EligibilityStatus.REVIEW_REQUIRED else 0
        )

        opp_data = OpportunityResponse.model_validate(opp).model_dump()
        item = SemanticOpportunityItem(
            **opp_data,
            semantic_similarity=raw_similarity,
            match_score=display_score,
            eligibility_status=hybrid["eligibility_status"],
            matched_skills=matched_skills,
            missing_skills=missing_skills,
            partially_matching_skills=partially_matching,
            match_reasons=reasons,
            skill_gap_summary=gap.get("skill_gap_summary"),
        )
        rank_key = (
            1 if has_any_overlap else 0,
            len(gap["matched_required_skills"]) + len(shared_proj_techs),
            1 if partially_matching else 0,
            1 if title_overlap_count > 0 else 0,
            round(effective_score, 4),
            precision_ratio,
            is_eligible_or_partial,
            raw_similarity,
        )
        scored_entries.append((rank_key, item))

    if has_verified_skills:
        scored_entries.sort(key=lambda entry: entry[0], reverse=True)
        seen_signatures: set[tuple[str, str, str]] = set()
        deduped_items: list[SemanticOpportunityItem] = []
        duplicates_removed = 0
        for _key, item in scored_entries:
            opp_type_val = (
                item.opportunity_type.value
                if hasattr(item.opportunity_type, "value")
                else str(item.opportunity_type)
            )
            sig = (
                " ".join(item.title.lower().split()),
                " ".join(item.company.lower().split()),
                opp_type_val,
            )
            if sig in seen_signatures:
                duplicates_removed += 1
                continue
            seen_signatures.add(sig)
            deduped_items.append(item)

        if duplicates_removed > 0:
            total = max(len(deduped_items), total - duplicates_removed)
            total_pages = math.ceil(total / page_size) if total > 0 else 0

        items = deduped_items[offset : offset + page_size]
    else:
        items = [entry[1] for entry in scored_entries]

    response = RecommendationListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        profile_updated_at=profile.updated_at,
        personalization_status=effective_status,
    )
    await cache.set(cache_key, response, ttl=60.0)
    return response
