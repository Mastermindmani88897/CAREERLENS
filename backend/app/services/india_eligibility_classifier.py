"""
Deterministic India Residency & Geographic Eligibility Classifier.

Evaluates structured location fields, provider-specific metadata, work mode,
opportunity type, and explicit eligibility/residency statements to classify every
opportunity into one of three strictly separated statuses:

- ``india_eligible_verified``:
    Candidates residing in India are explicitly eligible (e.g., India-based
    vacancies regardless of company HQ, remote positions explicitly open to
    India, worldwide/global remote roles, or global/India hackathons & contests).
- ``india_ineligible_verified``:
    Explicitly restricted to other countries/regions or requiring non-Indian
    work authorization/citizenship without India inclusion.
- ``eligibility_unknown``:
    Insufficient or ambiguous geographic information (for example, bare "Remote"
    with no country or region scope). NEVER treated as verified India-eligible.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.models.enums import (
    IndiaEligibilityScope,
    IndiaEligibilityStatus,
    OpportunitySource,
    OpportunityType,
    WorkMode,
)


@dataclass(frozen=True, slots=True)
class IndiaEligibilityResult:
    """Structured India eligibility output persisted on Opportunity records."""

    eligible_countries: list[str]
    excluded_countries: list[str]
    work_location: str | None
    remote_scope: str | None
    india_eligible: bool
    india_eligibility_status: IndiaEligibilityStatus
    eligibility_evidence: str | None
    eligibility_source: str | None


# Normalized ISO-like country / global identifiers
_INDIA_ALIASES: frozenset[str] = frozenset(
    {
        "in",
        "ind",
        "india",
        "republic of india",
        "bharat",
        "pan india",
        "pan-india",
        "all over india",
        "anywhere in india",
    }
)

_GLOBAL_ALIASES: frozenset[str] = frozenset(
    {
        "worldwide",
        "global",
        "globally",
        "anywhere",
        "anywhere in the world",
        "work from anywhere",
        "all countries",
        "international",
        "world",
        "earth",
    }
)

# Normalized country codes for common hiring markets (excluding India)
_COUNTRY_ALIASES: dict[str, str] = {
    "us": "US",
    "usa": "US",
    "u.s.": "US",
    "u.s.a.": "US",
    "united states": "US",
    "united states of america": "US",
    "uk": "GB",
    "u.k.": "GB",
    "gb": "GB",
    "gbr": "GB",
    "great britain": "GB",
    "united kingdom": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern ireland": "GB",
    "pl": "PL",
    "poland": "PL",
    "polska": "PL",
    "de": "DE",
    "deu": "DE",
    "germany": "DE",
    "deutschland": "DE",
    "fr": "FR",
    "france": "FR",
    "nl": "NL",
    "netherlands": "NL",
    "the netherlands": "NL",
    "holland": "NL",
    "es": "ES",
    "spain": "ES",
    "it": "IT",
    "italy": "IT",
    "pt": "PT",
    "portugal": "PT",
    "ie": "IE",
    "ireland": "IE",
    "ch": "CH",
    "switzerland": "CH",
    "at": "AT",
    "austria": "AT",
    "be": "BE",
    "belgium": "BE",
    "se": "SE",
    "sweden": "SE",
    "no": "NO",
    "norway": "NO",
    "dk": "DK",
    "denmark": "DK",
    "fi": "FI",
    "finland": "FI",
    "cz": "CZ",
    "czechia": "CZ",
    "czech republic": "CZ",
    "ro": "RO",
    "romania": "RO",
    "ua": "UA",
    "ukraine": "UA",
    "ca": "CA",
    "can": "CA",
    "canada": "CA",
    "au": "AU",
    "aus": "AU",
    "australia": "AU",
    "nz": "NZ",
    "new zealand": "NZ",
    "sg": "SG",
    "singapore": "SG",
    "jp": "JP",
    "japan": "JP",
    "kr": "KR",
    "south korea": "KR",
    "il": "IL",
    "israel": "IL",
    "ae": "AE",
    "uae": "AE",
    "united arab emirates": "AE",
    "br": "BR",
    "brazil": "BR",
    "mx": "MX",
    "mexico": "MX",
    "ar": "AR",
    "argentina": "AR",
    "za": "ZA",
    "south africa": "ZA",
    "pk": "PK",
    "pakistan": "PK",
    "bd": "BD",
    "bangladesh": "BD",
    "ph": "PH",
    "philippines": "PH",
    "id": "ID",
    "indonesia": "ID",
    "vn": "VN",
    "vietnam": "VN",
    "my": "MY",
    "malaysia": "MY",
}

_FOREIGN_REGION_ALIASES: dict[str, str] = {
    "europe": "EUROPE",
    "eu": "EU",
    "european union": "EU",
    "eea": "EEA",
    "emea": "EMEA",
    "uk & ireland": "UK_IRELAND",
    "uk and ireland": "UK_IRELAND",
    "north america": "NORTH_AMERICA",
    "us & canada": "NORTH_AMERICA",
    "us and canada": "NORTH_AMERICA",
    "usa & canada": "NORTH_AMERICA",
    "usa and canada": "NORTH_AMERICA",
    "americas": "AMERICAS",
    "latam": "LATAM",
    "latin america": "LATAM",
    "south america": "SOUTH_AMERICA",
    "dach": "DACH",
    "nordics": "NORDICS",
    "benelux": "BENELUX",
    "mena": "MENA",
    "anz": "ANZ",
    "oceania": "OCEANIA",
    "africa": "AFRICA",
}

_INDIAN_CITIES: frozenset[str] = frozenset(
    {
        "bengaluru",
        "bangalore",
        "hyderabad",
        "pune",
        "mumbai",
        "navi mumbai",
        "thane",
        "chennai",
        "gurugram",
        "gurgaon",
        "noida",
        "greater noida",
        "new delhi",
        "delhi",
        "delhi ncr",
        "ncr",
        "kolkata",
        "ahmedabad",
        "kochi",
        "cochin",
        "thiruvananthapuram",
        "trivandrum",
        "jaipur",
        "chandigarh",
        "mohali",
        "indore",
        "coimbatore",
        "nagpur",
        "bhubaneswar",
        "visakhapatnam",
        "vizag",
        "surat",
        "vadodara",
        "lucknow",
        "patna",
        "bhopal",
        "mysuru",
        "mysore",
        "mangaluru",
        "mangalore",
        "guwahati",
        "dehradun",
        "madurai",
        "nashik",
        "rajkot",
        "kanpur",
    }
)

_INDIAN_STATES: frozenset[str] = frozenset(
    {
        "karnataka",
        "maharashtra",
        "telangana",
        "tamil nadu",
        "haryana",
        "uttar pradesh",
        "gujarat",
        "west bengal",
        "kerala",
        "rajasthan",
        "punjab",
        "madhya pradesh",
        "odisha",
        "andhra pradesh",
        "bihar",
        "assam",
        "jharkhand",
        "uttarakhand",
        "goa",
        "delhi",
        "chandigarh",
    }
)

# Major unambiguous non-Indian cities (used only when country is omitted)
_FOREIGN_CITIES: dict[str, str] = {
    "san francisco": "US",
    "new york": "US",
    "new york city": "US",
    "nyc": "US",
    "seattle": "US",
    "austin": "US",
    "boston": "US",
    "chicago": "US",
    "los angeles": "US",
    "san jose": "US",
    "palo alto": "US",
    "mountain view": "US",
    "sunnyvale": "US",
    "menlo park": "US",
    "denver": "US",
    "atlanta": "US",
    "miami": "US",
    "dallas": "US",
    "washington": "US",
    "washington dc": "US",
    "washington, d.c.": "US",
    "london": "GB",
    "manchester": "GB",
    "edinburgh": "GB",
    "cambridge, uk": "GB",
    "bristol": "GB",
    "berlin": "DE",
    "munich": "DE",
    "münchen": "DE",
    "hamburg": "DE",
    "frankfurt": "DE",
    "cologne": "DE",
    "stuttgart": "DE",
    "warsaw": "PL",
    "warszawa": "PL",
    "krakow": "PL",
    "kraków": "PL",
    "wroclaw": "PL",
    "gdansk": "PL",
    "poznan": "PL",
    "paris": "FR",
    "lyon": "FR",
    "amsterdam": "NL",
    "rotterdam": "NL",
    "utrecht": "NL",
    "madrid": "ES",
    "barcelona": "ES",
    "lisbon": "PT",
    "dublin": "IE",
    "zurich": "CH",
    "zürich": "CH",
    "geneva": "CH",
    "stockholm": "SE",
    "copenhagen": "DK",
    "oslo": "NO",
    "helsinki": "FI",
    "vienna": "AT",
    "brussels": "BE",
    "milan": "IT",
    "rome": "IT",
    "toronto": "CA",
    "vancouver": "CA",
    "montreal": "CA",
    "ottawa": "CA",
    "calgary": "CA",
    "sydney": "AU",
    "melbourne": "AU",
    "brisbane": "AU",
    "perth": "AU",
    "auckland": "NZ",
    "singapore": "SG",
    "tokyo": "JP",
    "tel aviv": "IL",
    "dubai": "AE",
    "abu dhabi": "AE",
    "sao paulo": "BR",
    "buenos aires": "AR",
    "mexico city": "MX",
}

_US_STATE_CODES: frozenset[str] = frozenset(
    {
        "al",
        "ak",
        "az",
        "ar",
        "ca",
        "co",
        "ct",
        "de",
        "fl",
        "ga",
        "hi",
        "id",
        "il",
        "in",
        "ia",
        "ks",
        "ky",
        "la",
        "me",
        "md",
        "ma",
        "mi",
        "mn",
        "ms",
        "mo",
        "mt",
        "ne",
        "nv",
        "nh",
        "nj",
        "nm",
        "ny",
        "nc",
        "nd",
        "oh",
        "ok",
        "or",
        "pa",
        "ri",
        "sc",
        "sd",
        "tn",
        "tx",
        "ut",
        "vt",
        "va",
        "wa",
        "wv",
        "wi",
        "wy",
        "dc",
    }
)

_GENERIC_REMOTE_WORDS: frozenset[str] = frozenset(
    {
        "remote",
        "fully remote",
        "100% remote",
        "work from home",
        "wfh",
        "telecommute",
        "virtual",
        "online",
        "remote only",
        "anywhere (remote)",
    }
)

# Regex patterns (explicitly avoiding false positives like "Indiana" or "Indianapolis")
_INDIA_EXCLUDE_RE = re.compile(
    r"\b(?:"
    r"exclud(?:e|es|ing)\s+india|"
    r"except\s+india|"
    r"not\s+(?:open|eligible|available|hiring)\s+(?:to|in|for)\s+(?:candidates\s+(?:in|from)\s+|residents\s+of\s+)?india|"
    r"india\s+(?:excluded|not\s+eligible)"
    r")\b",
    re.IGNORECASE,
)

_INDIA_EXPLICIT_TEXT_RE = re.compile(
    r"\b(?:"
    r"(?:open|eligible|hiring|recruiting)\s+(?:to|for|in)\s+(?:candidates|applicants|residents|participants|developers|students)?\s*(?:residing\s+|based\s+|located\s+)?(?:in|from)\s+india|"
    r"(?:based|residing|located)\s+in\s+india|"
    r"remote\s*[-–—:,()/]+\s*india|"
    r"india\s*[-–—:,()/]+\s*remote|"
    r"work\s+from\s+(?:home\s+(?:in\s+)?|anywhere\s+in\s+)india|"
    r"anywhere\s+in\s+india|"
    r"pan[-\s]india|"
    r"eligible\s+countries\s*[:\-][^.\n]*\bindia\b"
    r")\b",
    re.IGNORECASE,
)

_GLOBAL_EXPLICIT_TEXT_RE = re.compile(
    r"\b(?:"
    r"(?:hiring|open|remote|available)\s+(?:worldwide|globally|in\s+all\s+countries)|"
    r"worldwide\s+(?:remote|eligible|participants)|"
    r"open\s+to\s+(?:all\s+countries|international\s+(?:participants|applicants|candidates)|everyone)|"
    r"work\s+from\s+anywhere\s+in\s+the\s+world|"
    r"anywhere\s+in\s+the\s+world"
    r")\b",
    re.IGNORECASE,
)

_FOREIGN_RESTRICTION_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(
            r"\b(?:u\.?s\.?\s*citizens?\s*only|us\s*citizenship\s*(?:required|only)|"
            r"must\s+be\s+(?:a\s+)?u\.?s\.?\s*citizen|us\s+person\s+requirement)\b",
            re.IGNORECASE,
        ),
        "US",
        "U.S. citizenship requirement",
    ),
    (
        re.compile(
            r"\b(?:usa|u\.?s\.?a?|united states)\s+only\b|"
            r"\banywhere\s+in\s+(?:the\s+)?(?:usa|u\.?s\.?a?|united states)\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+"
            r"(?:the\s+)?(?:usa|u\.?s\.?a?|united states)\b|"
            r"\bauthorized\s+to\s+work\s+in\s+(?:the\s+)?(?:usa|u\.?s\.?a?|united states)\b",
            re.IGNORECASE,
        ),
        "US",
        "United States residency or work authorization restriction",
    ),
    (
        re.compile(
            r"\b(?:uk|u\.?k\.?|united kingdom)\s+only\b|"
            r"\banywhere\s+in\s+(?:the\s+)?(?:uk|united kingdom)\b|"
            r"\b(?:right|authorized|eligible)\s+to\s+work\s+in\s+"
            r"(?:the\s+)?(?:uk|united kingdom)\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+(?:the\s+)?(?:uk|united kingdom)\b",
            re.IGNORECASE,
        ),
        "GB",
        "United Kingdom residency or right-to-work restriction",
    ),
    (
        re.compile(
            r"\bpoland\s+only\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+poland\b|"
            r"\bauthorized\s+to\s+work\s+in\s+poland\b",
            re.IGNORECASE,
        ),
        "PL",
        "Poland residency or work authorization restriction",
    ),
    (
        re.compile(
            r"\bgermany\s+only\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+germany\b|"
            r"\b(?:work\s+permit|authorized\s+to\s+work)\s+(?:for|in)\s+germany\b",
            re.IGNORECASE,
        ),
        "DE",
        "Germany residency or work permit restriction",
    ),
    (
        re.compile(
            r"\bcanada\s+only\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+canada\b|"
            r"\bauthorized\s+to\s+work\s+in\s+canada\b",
            re.IGNORECASE,
        ),
        "CA",
        "Canada residency or work authorization restriction",
    ),
    (
        re.compile(
            r"\baustralia\s+only\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+australia\b|"
            r"\bworking\s+rights\s+in\s+australia\b",
            re.IGNORECASE,
        ),
        "AU",
        "Australia residency or working rights restriction",
    ),
    (
        re.compile(
            r"\b(?:eu|europe|european union)\s+only\b|"
            r"\banywhere\s+in\s+(?:europe|the\s+eu)\b|"
            r"\bmust\s+(?:reside|be\s+(?:located|based))\s+in\s+"
            r"(?:europe|the\s+eu|european union|emea|north america|latam)\b|"
            r"\b(?:emea|north america|latam)\s+only\b",
            re.IGNORECASE,
        ),
        "EUROPE",
        "Regional residency restriction outside India",
    ),
]

_CODEFORCES_REGIONAL_RE = re.compile(
    r"\b(?:"
    r"vk\s+cup|russian|ukraine|ukrainian|belarus|belarusian|kazakhstan|egyptian|arab|"
    r"latin\s+america|brasil|brazilian|usaco|national\s+olympiad|"
    r"only\s+for\s+(?:russian|ukrainian|egyptian|european)"
    r")\b",
    re.IGNORECASE,
)


def _clean(val: str | None) -> str:
    return " ".join((val or "").split()).strip()


def _strip_remote_decorators(token: str) -> str:
    """Clean decorators like 'Remote - ', 'Remote (', ', Only' around geographic tokens."""
    t = token.strip().lower()
    t = re.sub(r"^remote\s*[-–—:/|]*\s*", "", t)
    t = re.sub(r"\s*[-–—:/|]*\s*remote$", "", t)
    t = re.sub(r"\s+only$", "", t)
    t = t.strip("()[]{}.,; ")
    return " ".join(t.split())


def _split_geo_tokens(raw_value: str | None) -> list[str]:
    """Split multi-region strings such as 'USA, India / Worldwide' into cleaned tokens."""
    if not raw_value:
        return []
    parts = re.split(r"[,;/|&\n]+|\band\b|\bor\b", raw_value, flags=re.IGNORECASE)
    return [p.strip() for p in parts if p and p.strip()]


def _resolve_geo_token(
    raw_token: str,
    *,
    is_state_field: bool = False,
    has_non_india_country: bool = False,
) -> tuple[str | None, bool, bool]:
    """
    Resolve a single token into (normalized_code, is_india, is_global).

    Returns (None, False, False) when token is generic/ambiguous (e.g. 'Remote').
    """
    norm = _strip_remote_decorators(raw_token)
    if not norm or norm in _GENERIC_REMOTE_WORDS:
        return None, False, False

    if is_state_field and norm in _US_STATE_CODES:
        # e.g. 'IN' = Indiana, 'CA' = California when placed in location_state
        return "US", False, False

    if norm in _GLOBAL_ALIASES or "worldwide" in norm:
        return "GLOBAL", False, True

    if norm in _INDIA_ALIASES:
        return "IN", True, False

    # Avoid false positive: 'Indiana', 'Indianapolis', 'West Indies'
    if re.search(r"\b(?:indiana|indianapolis|west indies|east indies)\b", norm):
        return "US" if "indiana" in norm or "indianapolis" in norm else None, False, False

    if not has_non_india_country:
        if norm in _INDIAN_CITIES or norm in _INDIAN_STATES:
            return "IN", True, False
        if re.search(r"\bindia\b", norm):
            return "IN", True, False

    if norm in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[norm], False, False

    if norm in _FOREIGN_REGION_ALIASES:
        return _FOREIGN_REGION_ALIASES[norm], False, False

    if norm in _FOREIGN_CITIES:
        return _FOREIGN_CITIES[norm], False, False

    # Handle patterns like "anywhere in the us" or "remote in uk"
    for alias, code in _COUNTRY_ALIASES.items():
        if len(alias) > 2 and re.search(rf"\b{re.escape(alias)}\b", norm):
            return code, False, False
    for region, code in _FOREIGN_REGION_ALIASES.items():
        if len(region) > 2 and re.search(rf"\b{re.escape(region)}\b", norm):
            return code, False, False

    return None, False, False


def _format_work_location(
    city: str | None,
    state: str | None,
    country: str | None,
    work_mode: str,
    fallback_raw: str | None = None,
) -> str | None:
    parts = [p for p in (_clean(city), _clean(state), _clean(country)) if p]
    base = ", ".join(parts) if parts else (_clean(fallback_raw) or None)
    if base:
        if work_mode == WorkMode.REMOTE.value and "remote" not in base.lower():
            return f"Remote ({base})"
        return base
    if work_mode == WorkMode.REMOTE.value:
        return "Remote (Country Unspecified)"
    return None


def classify_india_eligibility(
    *,
    title: str | None = None,
    description: str | None = None,
    opportunity_type: OpportunityType | str | None = None,
    work_mode: WorkMode | str | None = None,
    source: OpportunitySource | str | None = None,
    location_city: str | None = None,
    location_state: str | None = None,
    location_country: str | None = None,
    external_metadata: dict[str, Any] | None = None,
) -> IndiaEligibilityResult:
    """
    Deterministically classify an opportunity for candidates residing in India.

    Company headquarters is NEVER used to reject an opportunity.
    Bare "remote" / empty location is NEVER assumed India-eligible.
    """
    meta = external_metadata if isinstance(external_metadata, dict) else {}
    wm_val = work_mode.value if isinstance(work_mode, WorkMode) else str(work_mode or "any").lower()
    opp_type_val = (
        opportunity_type.value
        if isinstance(opportunity_type, OpportunityType)
        else str(opportunity_type or "job").lower()
    )
    src_val = (
        source.value if isinstance(source, OpportunitySource) else str(source or "manual").lower()
    )

    clean_title = _clean(title)
    clean_desc = _clean(description)
    combined_text = f"{clean_title}\n{clean_desc}".strip()

    city = _clean(location_city) or None
    state = _clean(location_state) or None
    country = _clean(location_country) or None

    raw_loc_meta = _clean(str(meta.get("raw_location") or "")) or None
    # Guard against legacy RemoteOK placeholder string synthesized when raw API location was ""
    if src_val == "remoteok" and raw_loc_meta == "Remote / Worldwide" and not country:
        raw_loc_meta = None

    remotive_req_loc = _clean(str(meta.get("candidate_required_location") or "")) or None
    techsnap_elig = _clean(str(meta.get("eligibility") or "")) or None
    provider_meta = _clean(str(meta.get("provider") or "")).lower()

    eligible_codes: list[str] = []
    excluded_codes: list[str] = []

    def _add_country(code: str) -> None:
        if code and code not in eligible_codes:
            eligible_codes.append(code)

    # 1. Explicit India exclusion in description/eligibility overrides everything
    if _INDIA_EXCLUDE_RE.search(f"{combined_text} {techsnap_elig or ''}"):
        excluded_codes.append("IN")
        return IndiaEligibilityResult(
            eligible_countries=[],
            excluded_countries=excluded_codes,
            work_location=_format_work_location(city, state, country, wm_val, raw_loc_meta),
            remote_scope="country_restricted"
            if wm_val == WorkMode.REMOTE.value
            else "onsite_or_hybrid",
            india_eligible=False,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED,
            eligibility_evidence="Listing explicitly excludes candidates from India.",
            eligibility_source="description_restriction",
        )

    # 2. USAJOBS federal listings: US citizens / United States only
    if src_val == "usajobs":
        _add_country("US")
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes,
            excluded_countries=[],
            work_location=_format_work_location(city, state, country or "United States", wm_val),
            remote_scope="country_restricted",
            india_eligible=False,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED,
            eligibility_evidence="USAJOBS federal government role restricted to United States.",
            eligibility_source="usajobs.federal_country",
        )

    # 3. Codeforces online coding contests
    if src_val == "codeforces" or (
        opp_type_val == OpportunityType.CODING_CONTEST.value
        and wm_val == WorkMode.REMOTE.value
        and not country
    ):
        is_regional = bool(_CODEFORCES_REGIONAL_RE.search(combined_text))
        if is_regional:
            return IndiaEligibilityResult(
                eligible_countries=[],
                excluded_countries=[],
                work_location="Online (Regional/Restricted Contest)",
                remote_scope="region_restricted",
                india_eligible=False,
                india_eligibility_status=IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN,
                eligibility_evidence=(
                    "Contest title or description indicates regional scope; "
                    "India eligibility unverified."
                ),
                eligibility_source="codeforces.contest_scope",
            )
        return IndiaEligibilityResult(
            eligible_countries=["GLOBAL"],
            excluded_countries=[],
            work_location="Online (Worldwide)",
            remote_scope="global",
            india_eligible=True,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED,
            eligibility_evidence=(
                "Online coding contest open worldwide, including participants from India."
            ),
            eligibility_source="codeforces.global_contest"
            if src_val == "codeforces"
            else "online_global_contest",
        )

    # 4. Detect explicit non-India country in location_country first (protects e.g. 'Delhi, Canada')
    country_tokens = _split_geo_tokens(country or remotive_req_loc or raw_loc_meta)
    explicit_non_india_country = False
    for tok in country_tokens:
        code, is_in, is_glob = _resolve_geo_token(tok)
        if code and not is_in and not is_glob and code not in _FOREIGN_REGION_ALIASES.values():
            explicit_non_india_country = True
        elif is_in:
            explicit_non_india_country = False
            break

    # 5. Parse all structured location signals
    india_matched_via_location = False
    global_matched_via_location = False
    foreign_codes: list[str] = []
    evidence_source: str | None = None

    geo_inputs: list[tuple[str, bool, str]] = []
    if remotive_req_loc:
        geo_inputs.append((remotive_req_loc, False, "remotive.candidate_required_location"))
    if country:
        geo_inputs.append((country, False, "location_country"))
    if raw_loc_meta and raw_loc_meta != country:
        geo_inputs.append((raw_loc_meta, False, f"{src_val}.location"))
    if city:
        geo_inputs.append((city, False, "location_city"))
    if state:
        geo_inputs.append((state, True, "location_state"))

    for raw_field, is_state, src_label in geo_inputs:
        for tok in _split_geo_tokens(raw_field):
            code, is_in, is_glob = _resolve_geo_token(
                tok,
                is_state_field=is_state,
                has_non_india_country=explicit_non_india_country,
            )
            if code:
                _add_country(code)
                if is_in:
                    india_matched_via_location = True
                    evidence_source = evidence_source or src_label
                elif is_glob:
                    global_matched_via_location = True
                    evidence_source = evidence_source or src_label
                else:
                    if code not in foreign_codes:
                        foreign_codes.append(code)
                    evidence_source = evidence_source or src_label

    # Special rule for Adzuna foreign country endpoint (e.g. 'us', 'gb', 'pl')
    if src_val == "adzuna":
        adz_country = _clean(str(meta.get("country") or "")).lower()
        if adz_country == "in":
            _add_country("IN")
            india_matched_via_location = True
            evidence_source = "adzuna.in"
        elif adz_country and adz_country != "in":
            mapped = _COUNTRY_ALIASES.get(adz_country, adz_country.upper())
            _add_country(mapped)
            if mapped not in foreign_codes:
                foreign_codes.append(mapped)
            evidence_source = f"adzuna.{adz_country}"

    # 6. Check Techsnap / hackathon eligibility field & text
    if provider_meta == "techsnap_hackathons" or opp_type_val == OpportunityType.HACKATHON.value:
        elig_text = techsnap_elig or ""
        if elig_text:
            for pattern, f_code, reason in _FOREIGN_RESTRICTION_PATTERNS:
                if pattern.search(elig_text):
                    return IndiaEligibilityResult(
                        eligible_countries=[f_code],
                        excluded_countries=[],
                        work_location=_format_work_location(
                            city, state, country, wm_val, raw_loc_meta
                        ),
                        remote_scope="country_restricted",
                        india_eligible=False,
                        india_eligibility_status=IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED,
                        eligibility_evidence=f"Hackathon eligibility restricted: {reason}.",
                        eligibility_source="techsnap.eligibility"
                        if provider_meta
                        else "hackathon.eligibility",
                    )
            if re.search(
                r"\b(india|worldwide|global|everyone|open to all|all countries|international)\b",
                elig_text,
                re.IGNORECASE,
            ):
                _add_country("GLOBAL" if "india" not in elig_text.lower() else "IN")
                return IndiaEligibilityResult(
                    eligible_countries=eligible_codes,
                    excluded_countries=[],
                    work_location=_format_work_location(city, state, country, wm_val, raw_loc_meta)
                    or ("Online (Worldwide)" if wm_val == WorkMode.REMOTE.value else "India"),
                    remote_scope="global" if "GLOBAL" in eligible_codes else "india",
                    india_eligible=True,
                    india_eligibility_status=IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED,
                    eligibility_evidence=f"Hackathon eligibility confirmed: '{elig_text}'.",
                    eligibility_source="techsnap.eligibility"
                    if provider_meta
                    else "hackathon.eligibility",
                )

    # 7. Check explicit foreign residency / citizenship / country-only text restrictions
    text_foreign_hits: list[tuple[str, str]] = []
    for pattern, f_code, reason in _FOREIGN_RESTRICTION_PATTERNS:
        if pattern.search(combined_text):
            text_foreign_hits.append((f_code, reason))

    # Check explicit India or Worldwide phrases in description/title
    text_mentions_india = bool(_INDIA_EXPLICIT_TEXT_RE.search(combined_text))
    text_mentions_global = bool(_GLOBAL_EXPLICIT_TEXT_RE.search(combined_text))

    work_loc = _format_work_location(city, state, country, wm_val, raw_loc_meta or remotive_req_loc)

    # Resolution order:
    # A. Verified India inclusion in structured location (e.g. Bengaluru, India; Remote, India)
    #    unless overridden by strict foreign-only restriction without India text mention.
    if india_matched_via_location and not text_foreign_hits:
        remote_scope = (
            "india"
            if wm_val == WorkMode.REMOTE.value
            else ("global" if global_matched_via_location else "onsite_or_hybrid")
        )
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes or ["IN"],
            excluded_countries=[],
            work_location=work_loc or "India",
            remote_scope=remote_scope,
            india_eligible=True,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED,
            eligibility_evidence=(
                f"Explicit India location/eligibility detected ({work_loc or 'India'})."
            ),
            eligibility_source=evidence_source or "location_country",
        )

    # B. Explicit text confirms India eligibility (even if primary location lists another office)
    if text_mentions_india and (
        wm_val == WorkMode.REMOTE.value or not foreign_codes or india_matched_via_location
    ):
        _add_country("IN")
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes,
            excluded_countries=[],
            work_location=work_loc
            or ("Remote (India)" if wm_val == WorkMode.REMOTE.value else "India"),
            remote_scope="india" if wm_val == WorkMode.REMOTE.value else "onsite_or_hybrid",
            india_eligible=True,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED,
            eligibility_evidence=(
                "Description or requirements explicitly accept candidates based in India."
            ),
            eligibility_source="description_eligibility",
        )

    # C. Explicit foreign restriction in description OR foreign structured country/region
    if text_foreign_hits and not (global_matched_via_location or text_mentions_global):
        f_code, reason = text_foreign_hits[0]
        _add_country(f_code)
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes,
            excluded_countries=[],
            work_location=work_loc,
            remote_scope="country_restricted"
            if wm_val == WorkMode.REMOTE.value
            else "onsite_or_hybrid",
            india_eligible=False,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED,
            eligibility_evidence=f"Ineligible for India-based applicants: {reason}.",
            eligibility_source="description_restriction",
        )

    # D. Explicit Worldwide / Global location (not restricted to onsite foreign office)
    if (global_matched_via_location or text_mentions_global) and not (
        wm_val in (WorkMode.ONSITE.value, WorkMode.HYBRID.value) and foreign_codes
    ):
        _add_country("GLOBAL")
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes,
            excluded_countries=[],
            work_location=work_loc or "Remote (Worldwide)",
            remote_scope="global",
            india_eligible=True,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED,
            eligibility_evidence=(
                "Worldwide/global eligibility includes candidates residing in India."
            ),
            eligibility_source=evidence_source or "description_global",
        )

    # E. Foreign country/city/region specified (e.g. US, UK, Germany, Poland)
    if foreign_codes:
        is_region = any(code in _FOREIGN_REGION_ALIASES.values() for code in foreign_codes)
        return IndiaEligibilityResult(
            eligible_countries=eligible_codes,
            excluded_countries=[],
            work_location=work_loc,
            remote_scope=("region_restricted" if is_region else "country_restricted")
            if wm_val == WorkMode.REMOTE.value
            else "onsite_or_hybrid",
            india_eligible=False,
            india_eligibility_status=IndiaEligibilityStatus.INDIA_INELIGIBLE_VERIFIED,
            eligibility_evidence=(
                f"Location/eligibility scope ({', '.join(foreign_codes)}) does not include India."
            ),
            eligibility_source=evidence_source or "location_country",
        )

    # F. Generic Remote or missing location details -> NEVER guess India-eligible!
    if wm_val == WorkMode.REMOTE.value:
        return IndiaEligibilityResult(
            eligible_countries=[],
            excluded_countries=[],
            work_location=work_loc or "Remote (Country Unspecified)",
            remote_scope="unspecified",
            india_eligible=False,
            india_eligibility_status=IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN,
            eligibility_evidence=(
                "Listed as remote without explicit country or global eligibility; "
                "India eligibility is unverified."
            ),
            eligibility_source="remote_without_country",
        )

    return IndiaEligibilityResult(
        eligible_countries=[],
        excluded_countries=[],
        work_location=work_loc,
        remote_scope="unspecified",
        india_eligible=False,
        india_eligibility_status=IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN,
        eligibility_evidence=(
            "Country eligibility for India was not specified and cannot be verified."
        ),
        eligibility_source="unspecified_location",
    )


def classify_raw_opportunity(raw: Any) -> IndiaEligibilityResult:
    """Convenience wrapper accepting a RawOpportunityRow or schema-like object."""
    return classify_india_eligibility(
        title=getattr(raw, "title", None),
        description=getattr(raw, "description", None),
        opportunity_type=getattr(raw, "opportunity_type", None),
        work_mode=getattr(raw, "work_mode", None),
        source=getattr(raw, "source", None),
        location_city=getattr(raw, "location_city", None),
        location_state=getattr(raw, "location_state", None),
        location_country=getattr(raw, "location_country", None),
        external_metadata=getattr(raw, "external_metadata", None),
    )


def classify_opportunity_model(opp: Any) -> IndiaEligibilityResult:
    """Convenience wrapper accepting an Opportunity ORM model instance."""
    return classify_india_eligibility(
        title=getattr(opp, "title", None),
        description=getattr(opp, "description", None),
        opportunity_type=getattr(opp, "opportunity_type", None),
        work_mode=getattr(opp, "work_mode", None),
        source=getattr(opp, "source", None),
        location_city=getattr(opp, "location_city", None),
        location_state=getattr(opp, "location_state", None),
        location_country=getattr(opp, "location_country", None),
        external_metadata=getattr(opp, "external_metadata", None),
    )


def build_india_eligibility_clauses(
    opportunity_model: Any,
    *,
    india_only: bool = True,
    eligibility_scope: IndiaEligibilityScope | None = None,
) -> list[Any]:
    """
    Build SQLAlchemy WHERE clauses enforcing India residency eligibility filtering.

    Default behavior (`india_only=True`, `eligibility_scope=None` or `INDIA_ELIGIBLE_ONLY`)
    strictly selects verified India-eligible opportunities only.
    """
    scope = eligibility_scope
    if scope is None:
        scope = (
            IndiaEligibilityScope.INDIA_ELIGIBLE_ONLY if india_only else IndiaEligibilityScope.ALL
        )

    if scope == IndiaEligibilityScope.INDIA_ELIGIBLE_ONLY:
        return [
            opportunity_model.india_eligible.is_(True),
            opportunity_model.india_eligibility_status
            == IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED.value,
        ]
    if scope == IndiaEligibilityScope.UNVERIFIED_ONLY:
        return [
            opportunity_model.india_eligibility_status
            == IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN.value,
        ]
    if scope == IndiaEligibilityScope.INCLUDE_UNVERIFIED:
        return [
            opportunity_model.india_eligibility_status.in_(
                [
                    IndiaEligibilityStatus.INDIA_ELIGIBLE_VERIFIED.value,
                    IndiaEligibilityStatus.ELIGIBILITY_UNKNOWN.value,
                ]
            ),
        ]
    return []
