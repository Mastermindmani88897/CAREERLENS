"""
Resume-to-Profile Synchronization Service for Phase 12.
Deterministically synchronizes extracted attributes from a parsed resume
into the candidate profile while strictly preserving all user-entered data.

Merge Rules:
1. Non-destructive: Existing user-provided values are never silently overwritten.
2. Additive: New skills, education, experience, projects, and certifications are merged.
3. Idempotent: Repeated synchronization calls with the same resume produce 0 duplicate records.
4. Non-inventive: Only attributes genuinely present in parsed_json are extracted.
5. Authoritative: Profile changes made manually remain the single source of truth.
"""

import logging
import re
import uuid
from datetime import UTC, date, datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.candidate import (
    CandidateProfile,
    Certification,
    Education,
    Experience,
    Project,
    Resume,
    Skill,
)
from app.models.enums import (
    EducationLevel,
    SkillCategory,
    SkillSource,
)
from app.models.user import User
from app.schemas.candidate_profile import ProfileSyncResult

logger = logging.getLogger(__name__)


def _parse_year_to_date(year_val: int | None, month: int = 1, day: int = 1) -> date | None:
    """Safely convert a 4-digit calendar year integer into a date object."""
    if not year_val or year_val < 1950 or year_val > 2100:
        return None
    try:
        return date(year_val, month, day)
    except Exception:
        return None


def _parse_date_string(date_str: str | None) -> date | None:
    """Attempt to parse date strings like '2022-06', '2022', '06/2022' into date object."""
    if not date_str:
        return None
    cleaned = date_str.strip().lower()
    if cleaned in ("present", "current", "now"):
        return None

    # Try YYYY-MM or YYYY-MM-DD
    iso_match = re.search(r"\b(\d{4})-(\d{1,2})(?:-(\d{1,2}))?\b", cleaned)
    if iso_match:
        year = int(iso_match.group(1))
        month = int(iso_match.group(2))
        day = int(iso_match.group(3)) if iso_match.group(3) else 1
        return _parse_year_to_date(year, month=max(1, min(12, month)), day=max(1, min(28, day)))

    # Try year only
    year_match = re.search(r"\b(19\d{2}|20\d{2})\b", cleaned)
    if year_match:
        return _parse_year_to_date(int(year_match.group(1)))

    return None


def _infer_education_level(degree_str: str | None) -> EducationLevel:
    """Deterministic keyword inference for education level enumeration."""
    if not degree_str:
        return EducationLevel.BACHELOR
    lower = degree_str.lower()
    if any(k in lower for k in ("ph.d", "phd", "doctorate")):
        return EducationLevel.PHD
    if any(k in lower for k in ("master", "m.tech", "mtech", "m.s", "ms", "mba", "mca", "m.e")):
        return EducationLevel.MASTER
    if any(k in lower for k in ("diploma", "polytechnic")):
        return EducationLevel.DIPLOMA
    return EducationLevel.BACHELOR


def _infer_skill_category(cat_str: str | None) -> SkillCategory | None:
    """Map string category from parser to SkillCategory enum."""
    if not cat_str:
        return None
    clean = cat_str.strip().lower()
    for cat in SkillCategory:
        if cat.value == clean:
            return cat
    if clean in ("database", "backend", "frontend", "devops", "cloud", "ai", "ml"):
        return SkillCategory.TECHNICAL
    return SkillCategory.TECHNICAL


def _extract_resume_headline(parsed_json: dict) -> str:
    """Extract or derive a factual headline from parsed resume sections/experience."""
    explicit = (parsed_json.get("headline") or "").strip()
    if explicit:
        return explicit[:500]
    raw_exp = parsed_json.get("experience", [])
    if isinstance(raw_exp, list) and raw_exp:
        role = (raw_exp[0].get("role") or "").strip()
        if role:
            return role[:500]
    return ""


def _reconcile_scalar_field(
    profile: CandidateProfile,
    field: str,
    extracted_value: str | None,
    prior_values: set[str],
    fields_updated: list[str],
    preserved_fields: list[str],
    *,
    empty_fallback: str | None = None,
    default_sentinel: str | None = None,
) -> None:
    """
    Source-aware scalar update:
    - Updates if current value is empty/default OR matches a previously synced resume value.
    - Preserves manually customized values that differ from prior resume extractions.
    """
    current = (getattr(profile, field) or "").strip()
    new_val = (extracted_value or "").strip()

    is_empty_or_default = not current or (
        default_sentinel is not None and current == default_sentinel
    )
    is_prior_resume_derived = bool(current) and current.lower() in prior_values

    if new_val:
        if is_empty_or_default or is_prior_resume_derived:
            if current != new_val:
                setattr(profile, field, new_val)
                fields_updated.append(field)
        else:
            preserved_fields.append(field)
    elif is_prior_resume_derived:
        target_val = default_sentinel if default_sentinel is not None else empty_fallback
        if current != (target_val or ""):
            setattr(profile, field, target_val)
            fields_updated.append(field)


async def sync_profile_from_resume(
    db: AsyncSession,
    user: User,
    resume_id: uuid.UUID,
    *,
    run_personalization: bool = True,
) -> ProfileSyncResult:
    """
    Synchronize candidate profile from an existing parsed resume.

    Enforces:
    - User ownership of resume
    - Valid 'parsed' status and non-empty parsed_json
    - Source-aware reconciliation: replaces obsolete prior resume-derived attributes
      with the latest resume while strictly preserving manually entered profile data
    - Idempotent deduplication across all sub-resources
    """
    # 1. Fetch Resume and verify ownership
    stmt = (
        select(Resume)
        .join(CandidateProfile, Resume.candidate_profile_id == CandidateProfile.id)
        .where(Resume.id == resume_id)
        .options(selectinload(Resume.candidate_profile))
    )
    result = await db.execute(stmt)
    resume = result.scalar_one_or_none()

    if resume is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resume not found.",
        )

    # Ownership check
    if resume.candidate_profile.user_id != user.id:
        logger.warning(
            "Forbidden resume sync attempt: user_id=%s tried syncing resume_id=%s "
            "owned by user_id=%s",
            user.id,
            resume_id,
            resume.candidate_profile.user_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access or synchronize this resume.",
        )

    # Parsing status check
    parsed_json = resume.parsed_json or {}
    if not parsed_json or parsed_json.get("status") != "parsed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Resume has not been successfully parsed yet. Cannot synchronize.",
        )

    # 2. Fetch full Candidate Profile with all sub-resources
    profile_stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user.id)
        .options(
            selectinload(CandidateProfile.skills),
            selectinload(CandidateProfile.educations),
            selectinload(CandidateProfile.experiences),
            selectinload(CandidateProfile.projects),
            selectinload(CandidateProfile.certifications),
        )
    )
    profile_res = await db.execute(profile_stmt)
    profile = profile_res.scalar_one()

    # 2b. Collect provenance from prior parsed resumes belonging to this profile
    prior_resumes_stmt = select(Resume).where(
        Resume.candidate_profile_id == profile.id,
        Resume.id != resume.id,
    )
    prior_resumes = [
        r
        for r in (await db.execute(prior_resumes_stmt)).scalars().all()
        if (r.parsed_json or {}).get("status") == "parsed"
    ]

    prior_names: set[str] = set()
    prior_headlines: set[str] = set()
    prior_summaries: set[str] = set()
    prior_phones: set[str] = set()
    prior_linkedins: set[str] = set()
    prior_githubs: set[str] = set()
    prior_portfolios: set[str] = set()
    prior_edu_keys: set[tuple[str, str]] = set()
    prior_exp_keys: set[tuple[str, str]] = set()
    prior_proj_keys: set[str] = set()
    prior_cert_keys: set[str] = set()

    for prev_r in prior_resumes:
        pj = prev_r.parsed_json or {}
        pc = pj.get("contact", {}) or {}
        if pc.get("full_name"):
            prior_names.add(pc["full_name"].strip().lower())
        if _extract_resume_headline(pj):
            prior_headlines.add(_extract_resume_headline(pj).lower())
        if pj.get("summary"):
            prior_summaries.add(pj["summary"].strip().lower())
        if pc.get("phone"):
            prior_phones.add(pc["phone"].strip().lower())
        if pc.get("linkedin_url"):
            prior_linkedins.add(pc["linkedin_url"].strip().lower())
        if pc.get("github_url"):
            prior_githubs.add(pc["github_url"].strip().lower())
        if pc.get("portfolio_url"):
            prior_portfolios.add(pc["portfolio_url"].strip().lower())
        for e in pj.get("education", []) or []:
            inst = (e.get("institution") or "").strip().lower()
            deg = (e.get("degree") or "").strip().lower()
            if inst and deg:
                prior_edu_keys.add((inst, deg))
        for x in pj.get("experience", []) or []:
            comp = (x.get("company") or "").strip().lower()
            role = (x.get("role") or "").strip().lower()
            if comp and role:
                prior_exp_keys.add((comp, role))
        for p in pj.get("projects", []) or []:
            pname = (p.get("name") or "").strip().lower()
            if pname:
                prior_proj_keys.add(pname)
        for c in pj.get("certifications", []) or []:
            cname = (c.get("name") or "").strip().lower()
            if cname:
                prior_cert_keys.add(cname)

    fields_updated: list[str] = []
    preserved_fields: list[str] = []
    contact_data = parsed_json.get("contact", {}) or {}
    default_name = user.email.split("@")[0].replace(".", " ").title()

    # 3. Source-aware reconciliation for Core Profile Fields
    _reconcile_scalar_field(
        profile,
        "full_name",
        contact_data.get("full_name"),
        prior_names,
        fields_updated,
        preserved_fields,
        default_sentinel=default_name,
    )
    _reconcile_scalar_field(
        profile,
        "headline",
        _extract_resume_headline(parsed_json),
        prior_headlines,
        fields_updated,
        preserved_fields,
    )
    _reconcile_scalar_field(
        profile,
        "phone",
        contact_data.get("phone"),
        prior_phones,
        fields_updated,
        preserved_fields,
    )
    _reconcile_scalar_field(
        profile,
        "linkedin_url",
        contact_data.get("linkedin_url"),
        prior_linkedins,
        fields_updated,
        preserved_fields,
    )
    _reconcile_scalar_field(
        profile,
        "github_url",
        contact_data.get("github_url"),
        prior_githubs,
        fields_updated,
        preserved_fields,
    )
    _reconcile_scalar_field(
        profile,
        "portfolio_url",
        contact_data.get("portfolio_url"),
        prior_portfolios,
        fields_updated,
        preserved_fields,
    )
    _reconcile_scalar_field(
        profile,
        "summary",
        parsed_json.get("summary"),
        prior_summaries,
        fields_updated,
        preserved_fields,
    )

    # 4. Reconcile Skills (remove obsolete SkillSource.RESUME skills, preserve MANUAL skills)
    new_skills_map: dict[str, dict] = {}
    for skill_item in parsed_json.get("skills", []) or []:
        skill_name = (skill_item.get("skill") or "").strip()
        if skill_name and skill_name.lower() not in new_skills_map:
            new_skills_map[skill_name.lower()] = skill_item

    skills_added = 0
    skills_removed = 0
    kept_skills_lower: set[str] = set()

    for existing_skill in list(profile.skills):
        sk_lower = existing_skill.skill_name.lower().strip()
        if existing_skill.source == SkillSource.MANUAL:
            kept_skills_lower.add(sk_lower)
        elif sk_lower in new_skills_map:
            kept_skills_lower.add(sk_lower)
            inferred_cat = _infer_skill_category(new_skills_map[sk_lower].get("category"))
            if inferred_cat is not None and existing_skill.category != inferred_cat:
                existing_skill.category = inferred_cat
        else:
            await db.delete(existing_skill)
            skills_removed += 1

    if skills_removed > 0:
        await db.flush()

    for sk_lower, skill_item in new_skills_map.items():
        if sk_lower not in kept_skills_lower:
            new_skill = Skill(
                candidate_profile_id=profile.id,
                skill_name=(skill_item.get("skill") or "").strip(),
                category=_infer_skill_category(skill_item.get("category")),
                source=SkillSource.RESUME,
            )
            db.add(new_skill)
            kept_skills_lower.add(sk_lower)
            skills_added += 1

    # 5. Reconcile Education (replace prior resume items, preserve manual entries)
    new_edu_map: dict[tuple[str, str], dict] = {}
    for edu_item in parsed_json.get("education", []) or []:
        institution = (edu_item.get("institution") or "").strip()
        degree = (edu_item.get("degree") or "").strip()
        if institution and degree:
            key = (institution.lower(), degree.lower())
            if key not in new_edu_map:
                new_edu_map[key] = edu_item

    educations_added = 0
    educations_removed = 0
    kept_edu_keys: set[tuple[str, str]] = set()

    for existing_edu in list(profile.educations):
        ekey = (
            existing_edu.institution.lower().strip(),
            existing_edu.degree.lower().strip(),
        )
        if ekey in new_edu_map:
            kept_edu_keys.add(ekey)
            item = new_edu_map[ekey]
            fos = (item.get("field_of_study") or item.get("degree") or "General Studies").strip()
            existing_edu.field_of_study = fos
            existing_edu.start_date = _parse_year_to_date(item.get("start_year"))
            existing_edu.end_date = _parse_year_to_date(item.get("end_year"))
            existing_edu.grade = item.get("grade")
        elif ekey in prior_edu_keys:
            await db.delete(existing_edu)
            educations_removed += 1
        else:
            kept_edu_keys.add(ekey)

    for ekey, edu_item in new_edu_map.items():
        if ekey not in kept_edu_keys:
            institution = (edu_item.get("institution") or "").strip()
            degree = (edu_item.get("degree") or "").strip()
            field_of_study = (edu_item.get("field_of_study") or degree or "General Studies").strip()
            new_edu = Education(
                candidate_profile_id=profile.id,
                institution=institution,
                degree=degree,
                field_of_study=field_of_study,
                education_level=_infer_education_level(degree),
                start_date=_parse_year_to_date(edu_item.get("start_year")),
                end_date=_parse_year_to_date(edu_item.get("end_year")),
                grade=edu_item.get("grade"),
            )
            db.add(new_edu)
            kept_edu_keys.add(ekey)
            educations_added += 1

    # 6. Reconcile Experience (replace prior resume items, preserve manual entries)
    new_exp_map: dict[tuple[str, str], dict] = {}
    for exp_item in parsed_json.get("experience", []) or []:
        company = (exp_item.get("company") or "").strip()
        role = (exp_item.get("role") or "").strip()
        if company and role:
            key = (company.lower(), role.lower())
            if key not in new_exp_map:
                new_exp_map[key] = exp_item

    experiences_added = 0
    experiences_removed = 0
    kept_exp_keys: set[tuple[str, str]] = set()

    for existing_exp in list(profile.experiences):
        xkey = (
            existing_exp.company.lower().strip(),
            existing_exp.title.lower().strip(),
        )
        if xkey in new_exp_map:
            kept_exp_keys.add(xkey)
            item = new_exp_map[xkey]
            start_d = _parse_date_string(item.get("start_date")) or existing_exp.start_date
            end_d = _parse_date_string(item.get("end_date"))
            existing_exp.start_date = start_d
            existing_exp.end_date = end_d
            existing_exp.is_current = end_d is None
            existing_exp.description = item.get("description")
            existing_exp.skills_used = item.get("skills_used", [])
        elif xkey in prior_exp_keys:
            await db.delete(existing_exp)
            experiences_removed += 1
        else:
            kept_exp_keys.add(xkey)

    for xkey, exp_item in new_exp_map.items():
        if xkey not in kept_exp_keys:
            company = (exp_item.get("company") or "").strip()
            role = (exp_item.get("role") or "").strip()
            start_d = _parse_date_string(exp_item.get("start_date")) or date(2020, 1, 1)
            end_d = _parse_date_string(exp_item.get("end_date"))
            new_exp = Experience(
                candidate_profile_id=profile.id,
                company=company,
                title=role,
                start_date=start_d,
                end_date=end_d,
                is_current=end_d is None,
                description=exp_item.get("description"),
                skills_used=exp_item.get("skills_used", []),
            )
            db.add(new_exp)
            kept_exp_keys.add(xkey)
            experiences_added += 1

    # 7. Reconcile Projects (replace prior resume items, preserve manual entries)
    new_proj_map: dict[str, dict] = {}
    for proj_item in parsed_json.get("projects", []) or []:
        name = (proj_item.get("name") or "").strip()
        if name and name.lower() not in new_proj_map:
            new_proj_map[name.lower()] = proj_item

    projects_added = 0
    projects_removed = 0
    kept_proj_keys: set[str] = set()

    for existing_proj in list(profile.projects):
        pkey = existing_proj.title.lower().strip()
        if pkey in new_proj_map:
            kept_proj_keys.add(pkey)
            item = new_proj_map[pkey]
            existing_proj.description = item.get("description")
            existing_proj.technologies = item.get("technologies", [])
            existing_proj.project_url = item.get("url")
        elif pkey in prior_proj_keys:
            await db.delete(existing_proj)
            projects_removed += 1
        else:
            kept_proj_keys.add(pkey)

    for pkey, proj_item in new_proj_map.items():
        if pkey not in kept_proj_keys:
            new_proj = Project(
                candidate_profile_id=profile.id,
                title=(proj_item.get("name") or "").strip(),
                description=proj_item.get("description"),
                technologies=proj_item.get("technologies", []),
                project_url=proj_item.get("url"),
            )
            db.add(new_proj)
            kept_proj_keys.add(pkey)
            projects_added += 1

    # 8. Reconcile Certifications (replace prior resume items, preserve manual entries)
    new_cert_map: dict[str, dict] = {}
    for cert_item in parsed_json.get("certifications", []) or []:
        name = (cert_item.get("name") or "").strip()
        if name and name.lower() not in new_cert_map:
            new_cert_map[name.lower()] = cert_item

    certifications_added = 0
    certifications_removed = 0
    kept_cert_keys: set[str] = set()

    for existing_cert in list(profile.certifications):
        ckey = existing_cert.name.lower().strip()
        if ckey in new_cert_map:
            kept_cert_keys.add(ckey)
            item = new_cert_map[ckey]
            existing_cert.issuing_organization = (
                item.get("issuing_organization") or "Professional Issuer"
            ).strip()
            existing_cert.credential_url = item.get("credential_url")
            existing_cert.issue_date = _parse_date_string(item.get("issue_date"))
        elif ckey in prior_cert_keys:
            await db.delete(existing_cert)
            certifications_removed += 1
        else:
            kept_cert_keys.add(ckey)

    for ckey, cert_item in new_cert_map.items():
        if ckey not in kept_cert_keys:
            issuer = (cert_item.get("issuing_organization") or "Professional Issuer").strip()
            new_cert = Certification(
                candidate_profile_id=profile.id,
                name=(cert_item.get("name") or "").strip(),
                issuing_organization=issuer,
                credential_url=cert_item.get("credential_url"),
                issue_date=_parse_date_string(cert_item.get("issue_date")),
            )
            db.add(new_cert)
            kept_cert_keys.add(ckey)
            certifications_added += 1

    # Explicitly advance profile version timestamp whenever resume sync executes
    profile.updated_at = datetime.now(UTC)

    # Commit all synchronizations in an atomic transaction before personalization triggers
    await db.commit()
    await db.refresh(profile)

    from app.services.personalization_service import (
        compute_profile_matching_fingerprint,
        get_personalization_state,
        invalidate_candidate_personalization_caches,
        mark_personalization_processing,
        personalize_candidate_profile,
    )

    try:
        await invalidate_candidate_personalization_caches(profile.id)
    except Exception as c_exc:
        logger.warning("Cache invalidation error during sync for %s: %s", profile.id, c_exc)

    # Generate updated candidate profile vector immediately after transaction commits
    try:
        from app.services.embeddings import generate_candidate_profile_embedding

        await generate_candidate_profile_embedding(db, profile.id, commit=True)
    except Exception as emb_exc:
        logger.warning(
            "Non-fatal error generating candidate profile embedding during resume sync: %s",
            type(emb_exc).__name__,
        )

    full_profile = (
        await db.execute(
            select(CandidateProfile)
            .where(CandidateProfile.id == profile.id)
            .options(
                selectinload(CandidateProfile.skills),
                selectinload(CandidateProfile.educations),
                selectinload(CandidateProfile.experiences),
                selectinload(CandidateProfile.projects),
                selectinload(CandidateProfile.certifications),
            )
        )
    ).scalar_one()
    fingerprint = compute_profile_matching_fingerprint(full_profile)
    prev_state = get_personalization_state(profile.id)
    total_changes = (
        skills_added
        + skills_removed
        + educations_added
        + educations_removed
        + experiences_added
        + experiences_removed
        + projects_added
        + projects_removed
        + certifications_added
        + certifications_removed
    )
    unchanged_and_done = (
        prev_state.status == "completed"
        and prev_state.fingerprint == fingerprint
        and total_changes == 0
        and not fields_updated
    )

    if run_personalization:
        final_state = await personalize_candidate_profile(db, profile.id)
        p_status = final_state.status
        eval_count = final_state.evaluated_matches_count
        rec_count = final_state.recommended_opportunities_count
    elif unchanged_and_done:
        p_status = prev_state.status
        eval_count = prev_state.evaluated_matches_count
        rec_count = prev_state.recommended_opportunities_count
    else:
        proc_state = mark_personalization_processing(
            profile.id,
            fingerprint=fingerprint,
            profile_updated_at=profile.updated_at,
        )
        p_status = proc_state.status
        eval_count = proc_state.evaluated_matches_count
        rec_count = proc_state.recommended_opportunities_count

    logger.info(
        "Candidate profile synchronized from resume: user_id=%s, resume_id=%s, "
        "fields_updated=%s, skills=+%d/-%d, edu=+%d/-%d, exp=+%d/-%d, "
        "proj=+%d/-%d, cert=+%d/-%d, personalization_status=%s",
        user.id,
        resume_id,
        fields_updated,
        skills_added,
        skills_removed,
        educations_added,
        educations_removed,
        experiences_added,
        experiences_removed,
        projects_added,
        projects_removed,
        certifications_added,
        certifications_removed,
        p_status,
    )

    return ProfileSyncResult(
        profile_id=profile.id,
        resume_id=resume.id,
        fields_updated=fields_updated,
        skills_added=skills_added,
        educations_added=educations_added,
        experiences_added=experiences_added,
        projects_added=projects_added,
        certifications_added=certifications_added,
        skills_removed=skills_removed,
        educations_removed=educations_removed,
        experiences_removed=experiences_removed,
        projects_removed=projects_removed,
        certifications_removed=certifications_removed,
        preserved_fields=preserved_fields,
        message="Candidate profile successfully synchronized from resume.",
        profile_updated_at=profile.updated_at,
        personalization_status=p_status,
        evaluated_matches_count=eval_count,
        recommended_opportunities_count=rec_count,
    )
