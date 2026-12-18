"""
Automatic Profile Personalization & Recommendation Recalculation Service (Phase 31).

Coordinates:
- Deterministic profile matching-fingerprint calculation (skills, headline, summary,
  experience, education, projects, certifications, work mode, employment type, location).
- Per-profile concurrency serialization & duplicate job suppression.
- Post-commit candidate embedding refresh and top-opportunity hybrid match recalculation.
- Stale cache invalidation across `recom:`, `matches:list:`, and `match:single:`.
- Process-safe status reporting (`idle`, `processing`, `completed`, `failed`) and safe retries.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.cache import cache
from app.models.candidate import CandidateProfile
from app.models.opportunity import Opportunity
from app.models.tracking import Match
from app.services.embeddings import generate_candidate_profile_embedding
from app.services.matching_service import compute_and_persist_match

logger = logging.getLogger(__name__)

# Bounded per-profile hybrid pre-evaluation cap for 512 MB / Neon responsiveness
_MAX_HYBRID_EVALUATIONS = 40
_MAX_RE_EVALUATE_EXISTING = 60


@dataclass
class PersonalizationState:
    """In-process status tracker for a candidate's background personalization run."""

    profile_id: uuid.UUID
    status: str = "idle"  # idle | processing | completed | failed
    fingerprint: str | None = None
    profile_updated_at: datetime | None = None
    evaluated_matches_count: int = 0
    recommended_opportunities_count: int = 0
    last_error: str | None = None
    updated_at: datetime | None = None


_STATES: dict[uuid.UUID, PersonalizationState] = {}
_PROFILE_LOCKS: dict[uuid.UUID, asyncio.Lock] = {}


def _get_lock(profile_id: uuid.UUID) -> asyncio.Lock:
    lock = _PROFILE_LOCKS.get(profile_id)
    if lock is None:
        lock = asyncio.Lock()
        _PROFILE_LOCKS[profile_id] = lock
    return lock


def compute_profile_matching_fingerprint(profile: CandidateProfile) -> str:
    """
    Build a deterministic SHA-256 fingerprint of all matching-relevant profile data.
    Non-matching edits (e.g. phone number, full_name, salary fields) are excluded so
    unrelated changes do not trigger redundant recommendation recalculation.
    """
    skills_list = sorted(
        f"{(s.skill_name or '').strip().lower()}|"
        f"{getattr(s.proficiency_level, 'value', s.proficiency_level) or ''}"
        for s in (profile.__dict__.get("skills") or [])
    )
    edu_list = sorted(
        f"{(e.degree or '').strip().lower()}|"
        f"{getattr(e.education_level, 'value', e.education_level) or ''}|"
        f"{(e.field_of_study or '').strip().lower()}"
        for e in (profile.__dict__.get("educations") or [])
    )
    exp_list = sorted(
        f"{(x.company or '').strip().lower()}|"
        f"{(x.title or '').strip().lower()}|"
        f"{x.start_date}|{x.end_date}|{bool(x.is_current)}"
        for x in (profile.__dict__.get("experiences") or [])
    )
    proj_list = sorted(
        f"{(p.title or '').strip().lower()}|"
        f"{','.join(sorted((t or '').strip().lower() for t in (p.technologies or [])))}"
        for p in (profile.__dict__.get("projects") or [])
    )
    cert_list = sorted(
        (c.name or "").strip().lower() for c in (profile.__dict__.get("certifications") or [])
    )

    payload = {
        "headline": (profile.headline or "").strip(),
        "summary": (profile.summary or "").strip(),
        "location_city": (profile.location_city or "").strip().lower(),
        "location_state": (profile.location_state or "").strip().lower(),
        "location_country": (profile.location_country or "").strip().lower(),
        "preferred_work_mode": (
            getattr(profile.preferred_work_mode, "value", profile.preferred_work_mode) or "any"
        ),
        "preferred_employment_type": (
            getattr(
                profile.preferred_employment_type,
                "value",
                profile.preferred_employment_type,
            )
            or "any"
        ),
        "open_to_relocation": bool(profile.open_to_relocation),
        "skills": skills_list,
        "educations": edu_list,
        "experiences": exp_list,
        "projects": proj_list,
        "certifications": cert_list,
    }
    raw = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def get_personalization_state(profile_id: uuid.UUID) -> PersonalizationState:
    """Return latest known personalization status for `profile_id`."""
    state = _STATES.get(profile_id)
    if state is None:
        state = PersonalizationState(profile_id=profile_id, status="idle")
        _STATES[profile_id] = state
    return state


def clear_personalization_states() -> None:
    """Reset in-process state trackers (used in tests for isolation)."""
    _STATES.clear()
    _PROFILE_LOCKS.clear()


async def invalidate_candidate_personalization_caches(profile_id: uuid.UUID) -> None:
    """Invalidate all cached recommendations and matches scoped to `profile_id`."""
    await cache.invalidate_prefix(f"recom:{profile_id}")
    await cache.invalidate_prefix(f"matches:list:{profile_id}")
    await cache.invalidate_prefix(f"match:single:{profile_id}")


def mark_personalization_processing(
    profile_id: uuid.UUID,
    fingerprint: str | None = None,
    profile_updated_at: datetime | None = None,
) -> PersonalizationState:
    """Transition state tracker to `processing` (preserving prior counts until replaced)."""
    prev = get_personalization_state(profile_id)
    state = PersonalizationState(
        profile_id=profile_id,
        status="processing",
        fingerprint=fingerprint or prev.fingerprint,
        profile_updated_at=profile_updated_at or prev.profile_updated_at,
        evaluated_matches_count=prev.evaluated_matches_count,
        recommended_opportunities_count=prev.recommended_opportunities_count,
        last_error=None,
        updated_at=datetime.now(UTC),
    )
    _STATES[profile_id] = state
    return state


async def _load_full_profile(db: AsyncSession, profile_id: uuid.UUID) -> CandidateProfile | None:
    stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.id == profile_id)
        .options(
            selectinload(CandidateProfile.skills),
            selectinload(CandidateProfile.educations),
            selectinload(CandidateProfile.experiences),
            selectinload(CandidateProfile.projects),
            selectinload(CandidateProfile.certifications),
        )
    )
    res = await db.execute(stmt)
    return res.scalar_one_or_none()


def _cosine_sim(vec_a: Any, vec_b: Any) -> float:
    if vec_a is None or vec_b is None:
        return 0.0
    try:
        a = [float(x) for x in vec_a]
        b = [float(x) for x in vec_b]
    except Exception:
        return 0.0
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return round(max(-1.0, min(1.0, dot / (norm_a * norm_b))), 4)


async def personalize_candidate_profile(
    db: AsyncSession,
    profile_id: uuid.UUID,
    *,
    force: bool = False,
) -> PersonalizationState:
    """
    Execute post-commit personalization for `profile_id`:
    1. Serialize concurrent requests per profile with asyncio.Lock.
    2. Deduplicate when matching fingerprint has not changed and already completed.
    3. Refresh candidate profile vector embedding.
    4. Re-evaluate existing active Match rows + top semantic/active opportunities.
    5. Invalidate caches and persist latest counts/status.
    """
    lock = _get_lock(profile_id)
    async with lock:
        profile = await _load_full_profile(db, profile_id)
        if profile is None:
            state = PersonalizationState(
                profile_id=profile_id,
                status="failed",
                last_error="Candidate profile not found.",
                updated_at=datetime.now(UTC),
            )
            _STATES[profile_id] = state
            return state

        fingerprint = compute_profile_matching_fingerprint(profile)
        saved_profile_updated_at = profile.updated_at
        current_state = get_personalization_state(profile_id)

        if (
            not force
            and current_state.status == "completed"
            and current_state.fingerprint == fingerprint
            and profile.profile_embedding is not None
        ):
            logger.debug(
                "Skipping duplicate personalization for profile %s (unchanged fingerprint %s)",
                profile_id,
                fingerprint,
            )
            return current_state

        mark_personalization_processing(
            profile_id,
            fingerprint=fingerprint,
            profile_updated_at=saved_profile_updated_at,
        )

        try:
            await invalidate_candidate_personalization_caches(profile_id)

            # 1. Refresh candidate profile vector embedding cleanly
            vector = await generate_candidate_profile_embedding(db, profile_id, commit=True)
            if vector is None and profile.profile_embedding is not None:
                vector = list(profile.profile_embedding)

            # Re-load profile after commit so collections remain intact
            profile = await _load_full_profile(db, profile_id)
            if profile is None:
                raise RuntimeError("Candidate profile missing after embedding refresh.")

            # 2. Gather existing matched opportunities so stale scores from prior resumes refresh
            existing_match_opp_stmt = (
                select(Match.opportunity_id)
                .join(Opportunity, Match.opportunity_id == Opportunity.id)
                .where(
                    Match.candidate_profile_id == profile_id,
                    Opportunity.is_active.is_(True),
                )
                .limit(_MAX_RE_EVALUATE_EXISTING)
            )
            existing_opp_ids = list((await db.execute(existing_match_opp_stmt)).scalars().all())

            # 3. Fetch top active opportunities aligned to the candidate's refreshed vector
            opp_pool: list[Opportunity] = []
            seen_ids: set[uuid.UUID] = set()

            if vector is not None and any(v != 0.0 for v in vector):
                dist_expr = Opportunity.job_embedding.cosine_distance(vector)
                top_stmt = (
                    select(Opportunity)
                    .options(selectinload(Opportunity.skills))
                    .where(
                        Opportunity.is_active.is_(True),
                        Opportunity.job_embedding.is_not(None),
                    )
                    .order_by(dist_expr.asc(), Opportunity.created_at.desc())
                    .limit(_MAX_HYBRID_EVALUATIONS)
                )
                for opp in (await db.execute(top_stmt)).scalars().all():
                    if opp.id not in seen_ids:
                        opp_pool.append(opp)
                        seen_ids.add(opp.id)

            # Also include active opportunities without embeddings or previously matched rows
            missing_ids = [oid for oid in existing_opp_ids if oid not in seen_ids]
            if missing_ids:
                extra_stmt = (
                    select(Opportunity)
                    .options(selectinload(Opportunity.skills))
                    .where(Opportunity.id.in_(missing_ids), Opportunity.is_active.is_(True))
                )
                for opp in (await db.execute(extra_stmt)).scalars().all():
                    if opp.id not in seen_ids:
                        opp_pool.append(opp)
                        seen_ids.add(opp.id)

            if not opp_pool:
                fallback_stmt = (
                    select(Opportunity)
                    .options(selectinload(Opportunity.skills))
                    .where(Opportunity.is_active.is_(True))
                    .order_by(Opportunity.created_at.desc())
                    .limit(_MAX_HYBRID_EVALUATIONS)
                )
                opp_pool = list((await db.execute(fallback_stmt)).scalars().all())

            for opp in opp_pool:
                sem_sim = _cosine_sim(vector, opp.job_embedding)
                await compute_and_persist_match(
                    db=db,
                    profile=profile,
                    opportunity=opp,
                    semantic_similarity=sem_sim,
                    commit=False,
                )

            await db.commit()

            # Count active recommendations and persisted matches
            rec_count_stmt = select(func.count(Opportunity.id)).where(
                Opportunity.is_active.is_(True),
                Opportunity.job_embedding.is_not(None),
            )
            rec_count = (await db.execute(rec_count_stmt)).scalar() or 0

            match_count_stmt = select(func.count(Match.id)).where(
                Match.candidate_profile_id == profile_id
            )
            match_count = (await db.execute(match_count_stmt)).scalar() or 0

            await invalidate_candidate_personalization_caches(profile_id)

            completed_state = PersonalizationState(
                profile_id=profile_id,
                status="completed",
                fingerprint=fingerprint,
                profile_updated_at=profile.updated_at,
                evaluated_matches_count=int(match_count),
                recommended_opportunities_count=int(rec_count),
                last_error=None,
                updated_at=datetime.now(UTC),
            )
            _STATES[profile_id] = completed_state

            logger.info(
                "Personalization complete for profile %s: evaluated=%d, active_opps=%d",
                profile_id,
                match_count,
                rec_count,
            )
            return completed_state

        except Exception as exc:
            await db.rollback()
            logger.error(
                "Personalization failed for profile %s: %s",
                profile_id,
                type(exc).__name__,
                exc_info=True,
            )
            failed_state = PersonalizationState(
                profile_id=profile_id,
                status="failed",
                fingerprint=fingerprint,
                profile_updated_at=saved_profile_updated_at,
                evaluated_matches_count=current_state.evaluated_matches_count,
                recommended_opportunities_count=current_state.recommended_opportunities_count,
                last_error=f"Personalization failed ({type(exc).__name__}). Retry available.",
                updated_at=datetime.now(UTC),
            )
            _STATES[profile_id] = failed_state
            return failed_state


async def run_background_personalization(profile_id: uuid.UUID, force: bool = False) -> None:
    """
    Execute `personalize_candidate_profile` inside a dedicated async DB session
    so it can safely run in FastAPI BackgroundTasks after the HTTP transaction commits.
    """
    from app.db.session import async_session_factory

    async with async_session_factory() as bg_db:
        await personalize_candidate_profile(bg_db, profile_id, force=force)
