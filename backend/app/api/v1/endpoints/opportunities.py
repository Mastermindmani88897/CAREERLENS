"""
Opportunity API endpoints for Phase 14 Opportunity Ingestion and Normalization.
Provides batch ingestion (CSV or JSON), paginated listing with filtering, and detail retrieval.
"""

import math
import uuid
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_active_user
from app.core.cache import (
    cache,
    make_opportunity_detail_key,
    make_opportunity_list_key,
)
from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import get_db
from app.models.enums import (
    EmploymentType,
    IndiaEligibilityScope,
    OpportunityType,
    WorkMode,
)
from app.models.opportunity import Opportunity, OpportunitySkill
from app.models.user import User
from app.schemas.opportunity import (
    OpportunityDetailResponse,
    OpportunityIngestResult,
    OpportunityListResponse,
    OpportunityResponse,
    OpportunitySortBy,
    RawOpportunityRow,
)
from app.services.india_eligibility_classifier import build_india_eligibility_clauses
from app.services.opportunity_ingest_service import (
    ingest_csv_content,
    ingest_raw_records,
)

logger = get_logger("opportunities_api")

router = APIRouter()


@router.post(
    "/ingest",
    response_model=OpportunityIngestResult,
    status_code=status.HTTP_200_OK,
    summary="Ingest batch opportunities via CSV file or JSON payload",
)
async def ingest_opportunities(
    request: Request,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OpportunityIngestResult:
    """
    Ingest opportunity listings from an uploaded CSV file or a JSON list of raw opportunity records.
    Normalizes text, URLs, dates, salaries, enums, and skills.
    Deduplicates against existing records deterministically.
    Requires active user authentication.
    """
    content_type = request.headers.get("content-type", "").lower()

    # 1. Handle multipart CSV upload
    if "multipart/form-data" in content_type:
        form = await request.form()
        file_obj = form.get("file")
        if file_obj is None or not hasattr(file_obj, "read"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Form field 'file' is required.",
            )
        filename = getattr(file_obj, "filename", "") or ""
        if filename and not filename.lower().endswith(".csv"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded file must be a .csv format file.",
            )
        try:
            content = await file_obj.read()
            result = await ingest_csv_content(db, content)
            logger.info(
                "User %s ingested CSV '%s': created=%d, skipped=%d, errors=%d",
                current_user.id,
                filename,
                result.created,
                result.skipped_duplicates,
                len(result.errors),
            )
            await cache.invalidate_prefix("opp:list")
            await cache.invalidate_prefix("recom:")
            return result
        except Exception as exc:
            logger.error("CSV ingestion failed unexpectedly: %s", exc, exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="An error occurred while processing the CSV file.",
            ) from None

    # 2. Handle JSON batch
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload.",
            ) from None

        raw_list = (
            body
            if isinstance(body, list)
            else body.get("records", [])
            if isinstance(body, dict)
            else []
        )
        if not raw_list:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "JSON payload must be a non-empty list of records or contain a 'records' field."
                ),
            )
        try:
            records = [RawOpportunityRow.model_validate(r) for r in raw_list]
        except Exception as val_exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Record schema validation error: {val_exc}",
            ) from None

        result = await ingest_raw_records(db, records)
        logger.info(
            "User %s ingested JSON batch of %d records: created=%d, skipped=%d, errors=%d",
            current_user.id,
            len(records),
            result.created,
            result.skipped_duplicates,
            len(result.errors),
        )
        await cache.invalidate_prefix("opp:list")
        await cache.invalidate_prefix("recom:")
        return result

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Either a CSV file or a JSON list of opportunity records must be provided.",
    )


@router.post(
    "/sync",
    status_code=status.HTTP_200_OK,
    summary="Trigger checkpoint-guarded live opportunity sync across configured connectors",
)
async def sync_live_opportunities(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    force: bool = Query(
        False,
        description="Run configured public connectors even if refresh interval has not elapsed",
    ),
) -> dict[str, object]:
    """
    Trigger a checkpoint-locked sync of configured public opportunity connectors
    (jobs, internships, hackathons, and coding contests) for authenticated users.
    """
    from app.services.connectors.orchestrator import sync_configured_connectors

    summaries = await sync_configured_connectors(db, force=force, only_if_empty=False)
    created_total = sum(s.ingest_result_created for s in summaries)
    if created_total > 0:
        await cache.invalidate_prefix("opp:list")
        await cache.invalidate_prefix("recom:")

    return {
        "synced_sources": [s.source for s in summaries],
        "created": created_total,
        "skipped": sum(s.ingest_result_skipped for s in summaries),
        "errors": sum(1 for s in summaries if s.status.value == "failed"),
        "details": [
            {
                "source": s.source,
                "status": s.status.value,
                "fetched": s.records_fetched,
                "created": s.ingest_result_created,
                "skipped": s.ingest_result_skipped,
                "error_message": s.error_message,
            }
            for s in summaries
        ],
    }


@router.get(
    "",
    response_model=OpportunityListResponse,
    include_in_schema=False,
)
@router.get(
    "/",
    response_model=OpportunityListResponse,
    summary="List opportunities with filtering, keyword search, sorting, and pagination",
)
async def list_opportunities(
    db: Annotated[AsyncSession, Depends(get_db)],
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    opportunity_type: OpportunityType | None = Query(
        None, description="Filter by opportunity type (job, internship, hackathon)"
    ),
    work_mode: WorkMode | None = Query(None, description="Filter by work mode"),
    employment_type: EmploymentType | None = Query(None, description="Filter by employment type"),
    location: str | None = Query(
        None, max_length=100, description="Filter by city, state, or country substring"
    ),
    min_experience_years: int | None = Query(
        None, ge=0, description="Lower bound for candidate experience filter"
    ),
    max_experience_years: int | None = Query(
        None, ge=0, description="Upper bound for candidate experience filter"
    ),
    keyword: str | None = Query(
        None,
        min_length=1,
        max_length=100,
        description=(
            "Search substring across title, company, description, "
            "location, or required/preferred skill names"
        ),
    ),
    india_only: bool = Query(
        True,
        description="Restrict discovery to verified India-eligible opportunities",
    ),
    eligibility_scope: IndiaEligibilityScope | None = Query(
        None,
        description=(
            "Optional eligibility filter scope: india_eligible_only (default), "
            "include_unverified, unverified_only, or all"
        ),
    ),
    sort_by: OpportunitySortBy = Query(OpportunitySortBy.NEWEST, description="Sorting criteria"),
) -> OpportunityListResponse:
    """
    Public opportunity discovery endpoint.
    Strictly discovers active opportunities (`is_active == True`) and by default
    filters to verified India-eligible opportunities (`india_eligible == True`).
    Supports keyword matching across core fields and relational skill names,
    mathematical experience interval overlap, category filters, and safe sorting.
    """
    effective_scope = eligibility_scope or (
        IndiaEligibilityScope.INDIA_ELIGIBLE_ONLY if india_only else IndiaEligibilityScope.ALL
    )

    # 0. Check cache for identical filter dimensions
    cache_params = {
        "page": page,
        "page_size": page_size,
        "opportunity_type": opportunity_type.value if opportunity_type else None,
        "work_mode": work_mode.value if work_mode else None,
        "employment_type": employment_type.value if employment_type else None,
        "location": location.strip() if location else None,
        "min_experience_years": min_experience_years,
        "max_experience_years": max_experience_years,
        "keyword": keyword.strip() if keyword else None,
        "eligibility_scope": effective_scope.value,
        "sort_by": sort_by.value if sort_by else None,
    }
    cache_key = make_opportunity_list_key(cache_params)
    cached_response = await cache.get(cache_key)
    if cached_response is not None and cached_response.total > 0:
        return cached_response

    # Auto-seed from configured public connectors if production/dev database is empty
    if settings.ENVIRONMENT.lower() != "test":
        from app.services.connectors.orchestrator import sync_configured_connectors

        sync_summaries = await sync_configured_connectors(db, only_if_empty=True)
        if any(s.ingest_result_created > 0 for s in sync_summaries):
            await cache.invalidate_prefix("opp:list")
            await cache.invalidate_prefix("recom:")

    # 1. Base filter: Public discovery is strictly limited to active opportunities
    #    and India eligibility scope (defaults to verified India-eligible only)
    base_filter = [
        Opportunity.is_active.is_(True),
        *build_india_eligibility_clauses(
            Opportunity,
            india_only=india_only,
            eligibility_scope=effective_scope,
        ),
    ]

    # 2. Opportunity type filter
    if opportunity_type is not None:
        base_filter.append(Opportunity.opportunity_type == opportunity_type)

    # 3. Work mode filter
    if work_mode is not None:
        base_filter.append(Opportunity.work_mode == work_mode)

    # 4. Employment type filter
    if employment_type is not None:
        base_filter.append(Opportunity.employment_type == employment_type)

    # 5. Location filter (matches city, state, country, or normalized work_location substring)
    if location and location.strip():
        loc_term = f"%{location.strip()}%"
        base_filter.append(
            or_(
                Opportunity.location_city.ilike(loc_term),
                Opportunity.location_state.ilike(loc_term),
                Opportunity.location_country.ilike(loc_term),
                Opportunity.work_location.ilike(loc_term),
            )
        )

    # 6. Experience range overlap semantics:
    # Opportunity interval: [min_experience_years, max_experience_years]
    # Filter interval: [min_experience_years, max_experience_years]
    # Overlap occurs when:
    # (Opportunity.max_experience_years is NULL or Opportunity.max_experience_years >= filter_min)
    # AND
    # (Opportunity.min_experience_years is NULL or Opportunity.min_experience_years <= filter_max)
    if min_experience_years is not None:
        base_filter.append(
            or_(
                Opportunity.max_experience_years.is_(None),
                Opportunity.max_experience_years >= min_experience_years,
            )
        )
    if max_experience_years is not None:
        base_filter.append(
            or_(
                Opportunity.min_experience_years.is_(None),
                Opportunity.min_experience_years <= max_experience_years,
            )
        )

    # 7. Keyword discovery: matches title, company, description, location, or relational skill names
    if keyword and keyword.strip():
        kw_term = f"%{keyword.strip()}%"
        skill_subquery = (
            select(OpportunitySkill.id)
            .where(
                OpportunitySkill.opportunity_id == Opportunity.id,
                OpportunitySkill.skill_name.ilike(kw_term),
            )
            .exists()
        )
        base_filter.append(
            or_(
                Opportunity.title.ilike(kw_term),
                Opportunity.company.ilike(kw_term),
                Opportunity.description.ilike(kw_term),
                Opportunity.location_city.ilike(kw_term),
                Opportunity.work_location.ilike(kw_term),
                skill_subquery,
            )
        )

    # 8. Total count query
    count_stmt = select(func.count(Opportunity.id)).where(*base_filter)
    total_res = await db.execute(count_stmt)
    total = total_res.scalar() or 0

    # 9. Sorting translation
    order_clause = Opportunity.created_at.desc()
    if sort_by == OpportunitySortBy.OLDEST:
        order_clause = Opportunity.created_at.asc()
    elif sort_by == OpportunitySortBy.DEADLINE_SOONEST:
        order_clause = Opportunity.application_deadline.asc().nulls_last()
    elif sort_by == OpportunitySortBy.TITLE_ASC:
        order_clause = Opportunity.title.asc()

    # 10. Paginated items query
    offset = (page - 1) * page_size
    items_stmt = (
        select(Opportunity)
        .where(*base_filter)
        .order_by(order_clause)
        .offset(offset)
        .limit(page_size)
    )
    items_res = await db.execute(items_stmt)
    items = items_res.scalars().all()

    total_pages = math.ceil(total / page_size) if total > 0 else 0

    response = OpportunityListResponse(
        items=[OpportunityResponse.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )
    await cache.set(cache_key, response, ttl=120.0)
    return response


@router.get(
    "/{id}",
    response_model=OpportunityDetailResponse,
    summary="Retrieve single opportunity details with associated skills",
)
async def get_opportunity(
    id: uuid.UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OpportunityDetailResponse:
    """
    Retrieve single opportunity details including relational skills by UUID.
    """
    cache_key = make_opportunity_detail_key(id)
    cached_opp = await cache.get(cache_key)
    if cached_opp is not None:
        return cached_opp

    stmt = select(Opportunity).options(selectinload(Opportunity.skills)).where(Opportunity.id == id)
    res = await db.execute(stmt)
    opp = res.scalar_one_or_none()

    if opp is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Opportunity not found.",
        )

    response = OpportunityDetailResponse.model_validate(opp)
    await cache.set(cache_key, response, ttl=300.0)
    return response


@router.get(
    "/{id}/related",
    response_model=list[OpportunityResponse],
    summary="Retrieve related active India-eligible opportunities",
)
async def get_related_opportunities(
    id: uuid.UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(4, ge=1, le=12, description="Maximum number of related opportunities"),
) -> list[OpportunityResponse]:
    """
    Return up to `limit` active, verified India-eligible opportunities related to `{id}`
    by opportunity type, skill overlap, or semantic similarity.
    """
    target_stmt = select(Opportunity).where(Opportunity.id == id)
    target = (await db.execute(target_stmt)).scalar_one_or_none()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Opportunity not found.",
        )

    filters = [
        Opportunity.is_active.is_(True),
        Opportunity.id != target.id,
        *build_india_eligibility_clauses(
            Opportunity,
            india_only=True,
            eligibility_scope=IndiaEligibilityScope.INDIA_ELIGIBLE_ONLY,
        ),
    ]
    pool_stmt = (
        select(Opportunity)
        .where(*filters)
        .order_by(Opportunity.posted_date.desc().nulls_last(), Opportunity.created_at.desc())
        .limit(60)
    )
    candidates = list((await db.execute(pool_stmt)).scalars().all())
    if not candidates:
        return []

    target_skills = {
        s.lower() for s in (target.required_skills or []) + (target.preferred_skills or [])
    }

    def _related_score(cand: Opportunity) -> tuple[int, int]:
        same_type = 1 if cand.opportunity_type == target.opportunity_type else 0
        cand_skills = {
            s.lower() for s in (cand.required_skills or []) + (cand.preferred_skills or [])
        }
        overlap = len(target_skills & cand_skills)
        return (same_type, overlap)

    ranked = sorted(candidates, key=_related_score, reverse=True)
    return [OpportunityResponse.model_validate(item) for item in ranked[:limit]]
