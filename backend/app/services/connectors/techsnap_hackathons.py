"""
Techsnap open hackathons connector for Phase 29 multi-platform discovery.

Official public JSON feed:
    GET https://techsnap.in/hackathons/feed.json

License & Attribution:
    CC BY 4.0 (https://techsnap.in/hackathons). Aggregates upcoming/open
    hackathons across Unstop, Devfolio, Devpost, Luma, KonfHub, and GDG.
Authentication: None required.
"""

from __future__ import annotations

import hashlib
from typing import Any

import httpx

from app.core.logging import get_logger
from app.models.enums import EmploymentType, OpportunitySource, OpportunityType, WorkMode
from app.schemas.opportunity import RawOpportunityRow
from app.services.connectors.base import (
    BaseOpportunityConnector,
    ConnectorBatchResult,
    _execute_with_retries,
)

logger = get_logger("connectors.techsnap_hackathons")

_FEED_URL = "https://techsnap.in/hackathons/feed.json"
_MAX_HACKATHONS = 120


def _stable_source_id(item: dict[str, Any]) -> str:
    """Derive a deterministic source_id for a hackathon item."""
    raw_url = (item.get("url") or item.get("apply_url") or "").strip()
    if raw_url:
        slug = raw_url.rstrip("/").rsplit("/", 1)[-1]
        if slug and len(slug) <= 80:
            return f"techsnap-{slug}"
    digest = hashlib.sha256(f"{item.get('title', '')}|{raw_url}".encode()).hexdigest()[:16]
    return f"techsnap-{digest}"


def _map_work_mode(mode: str | None) -> WorkMode:
    """Map Techsnap mode field ('online', 'hybrid', 'in_person') to WorkMode enum."""
    m = (mode or "").strip().lower()
    if m in ("online", "virtual", "remote"):
        return WorkMode.REMOTE
    if m == "hybrid":
        return WorkMode.HYBRID
    if m in ("in_person", "in-person", "offline", "onsite"):
        return WorkMode.ONSITE
    return WorkMode.ANY


def _parse_record(item: dict[str, Any]) -> RawOpportunityRow | None:
    """Map a single Techsnap hackathon feed item to RawOpportunityRow."""
    if not isinstance(item, dict):
        return None

    title = (item.get("title") or "").strip()
    if not title:
        return None

    reg_status = (item.get("registration_status") or "").strip().lower()
    is_active = reg_status != "closed"

    organiser = (item.get("organiser") or "").strip() or "Techsnap Hackathon Listing"
    apply_url = (item.get("apply_url") or item.get("url") or "").strip() or None
    if apply_url and not apply_url.lower().startswith(("http://", "https://")):
        apply_url = None

    raw_skills = item.get("skills")
    skills = (
        [str(s).strip() for s in raw_skills if isinstance(s, str) and s.strip()]
        if isinstance(raw_skills, list)
        else []
    )
    raw_topics = item.get("topics")
    topics = (
        [str(t).strip() for t in raw_topics if isinstance(t, str) and t.strip()]
        if isinstance(raw_topics, list)
        else []
    )

    desc_parts: list[str] = [f"Hackathon: {title} organized by {organiser}."]
    if item.get("eligibility"):
        desc_parts.append(f"Eligibility: {str(item['eligibility']).strip()}.")
    if item.get("prize_text"):
        desc_parts.append(f"Prizes: {str(item['prize_text']).strip()}.")
    if topics:
        desc_parts.append(f"Topics: {', '.join(topics[:6])}.")
    desc_parts.append("Source attribution: Techsnap Hackathons (https://techsnap.in/hackathons).")

    city = (item.get("city") or "").strip() or None
    country = (item.get("country") or "").strip() or None
    prize_summary = (item.get("prize_text") or "").strip() or None

    return RawOpportunityRow(
        title=title,
        company=organiser,
        description=" ".join(desc_parts),
        opportunity_type=OpportunityType.HACKATHON,
        employment_type=EmploymentType.ANY,
        work_mode=_map_work_mode(item.get("mode")),
        location_city=city,
        location_state=None,
        location_country=country,
        application_deadline=item.get("application_deadline"),
        registration_deadline=item.get("application_deadline"),
        event_start_time=item.get("start_date"),
        event_end_time=item.get("end_date"),
        prize_summary=prize_summary,
        job_url=apply_url,
        # Uses existing OpportunitySource.API enum to preserve database schema compatibility
        source=OpportunitySource.API,
        source_id=_stable_source_id(item),
        required_skills=skills if skills else None,
        preferred_skills=topics if topics else None,
        is_active=is_active,
        external_metadata={
            "provider": "techsnap_hackathons",
            "feed_url": item.get("url") or "",
            "registration_status": reg_status or "unknown",
            "eligibility": item.get("eligibility") or "",
            "free": item.get("free"),
            "attribution": "Techsnap (https://techsnap.in/hackathons, CC BY 4.0)",
        },
    )


class TechsnapHackathonsConnector(BaseOpportunityConnector):
    """Connector for Techsnap's CC BY 4.0 open hackathon JSON feed."""

    source_name = "techsnap_hackathons"
    rate_limit_delay = 0.0
    timeout = httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0)

    def is_configured(self) -> bool:
        """Public open JSON feed requires no credentials."""
        return True

    def get_auth_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "User-Agent": "CareerLens/0.5.0 (https://github.com/Mastermindmani88897/CAREERLENS)",
        }

    async def fetch_batch(
        self,
        cursor: Any | None = None,
    ) -> ConnectorBatchResult:
        """Fetch active and upcoming hackathons from Techsnap's public JSON feed."""
        if cursor is not None:
            return ConnectorBatchResult(records=[], next_cursor=None)

        async with httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=True,
        ) as client:
            try:
                response = await _execute_with_retries(
                    client=client,
                    url=_FEED_URL,
                    headers=self.get_auth_headers(),
                    max_retries=self.max_retries,
                    source_name=self.source_name,
                )
            except Exception as exc:
                return ConnectorBatchResult(
                    records=[],
                    next_cursor=None,
                    error=f"HTTP error: {exc}",
                )

        try:
            payload = response.json()
        except Exception as exc:
            return ConnectorBatchResult(
                records=[],
                next_cursor=None,
                error=f"Invalid JSON response: {exc}",
            )

        if not isinstance(payload, dict):
            return ConnectorBatchResult(
                records=[],
                next_cursor=None,
                error=f"Unexpected payload type: {type(payload).__name__}",
            )

        raw_items = payload.get("items") or []
        if not isinstance(raw_items, list):
            return ConnectorBatchResult(
                records=[],
                next_cursor=None,
                error="'items' field is not a list",
            )

        parsed_rows: list[RawOpportunityRow] = []
        for item in raw_items:
            row = _parse_record(item)
            if row is not None:
                parsed_rows.append(row)

        # Prioritize open/active hackathons first and bound batch size for constrained hosts
        active_rows = [r for r in parsed_rows if r.is_active]
        selected = active_rows[:_MAX_HACKATHONS]
        if len(selected) < _MAX_HACKATHONS:
            inactive_rows = [r for r in parsed_rows if not r.is_active]
            selected.extend(inactive_rows[: _MAX_HACKATHONS - len(selected)])

        logger.info(
            "[techsnap_hackathons] Fetched %d items, parsed %d (%d open/active, returning %d).",
            len(raw_items),
            len(parsed_rows),
            len(active_rows),
            len(selected),
        )
        return ConnectorBatchResult(
            records=selected,
            next_cursor=None,
            raw_count=len(raw_items),
        )
