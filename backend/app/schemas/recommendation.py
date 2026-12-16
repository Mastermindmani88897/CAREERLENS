"""
Pydantic schemas for Phase 17 Semantic Retrieval.
Defines strongly-typed models for candidate recommendation responses
and raw cosine semantic similarity scores.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import EligibilityStatus
from app.schemas.opportunity import OpportunityResponse


class SemanticOpportunityItem(OpportunityResponse):
    """
    Opportunity listing augmented with raw cosine semantic similarity and
    candidate-personalized hybrid fit metadata.
    """

    semantic_similarity: float = Field(
        ...,
        ge=-1.0,
        le=1.0,
        description=(
            "Raw cosine similarity between candidate profile and opportunity vector (-1.0 to 1.0)"
        ),
    )
    match_score: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Composite hybrid match score [0.0, 1.0] computed against latest profile",
    )
    eligibility_status: EligibilityStatus | None = Field(
        default=None,
        description="Deterministic eligibility classification (eligible, partial, review_required)",
    )
    matched_skills: list[str] = Field(
        default_factory=list,
        description="Verified candidate skills matching opportunity requirements",
    )
    missing_skills: list[str] = Field(
        default_factory=list,
        description="Required opportunity skills missing from candidate profile",
    )
    partially_matching_skills: list[str] = Field(
        default_factory=list,
        description="Related candidate skills partially covering missing requirements",
    )
    match_reasons: list[str] = Field(
        default_factory=list,
        description="Concise personalized explanation of why this opportunity matches",
    )
    skill_gap_summary: str | None = Field(
        default=None,
        description="Concise summary of skill alignment and priority learning gaps",
    )

    model_config = ConfigDict(from_attributes=True)


class RecommendationListResponse(BaseModel):
    """Paginated collection of personalized opportunity recommendations."""

    items: list[SemanticOpportunityItem] = Field(
        default_factory=list,
        description="Ranked list of personalized opportunities",
    )
    total: int = Field(..., ge=0, description="Total count of eligible matching opportunities")
    page: int = Field(..., ge=1, description="Current page number")
    page_size: int = Field(..., ge=1, le=100, description="Number of items per page")
    total_pages: int = Field(..., ge=0, description="Total number of pages")
    profile_updated_at: datetime | None = Field(
        default=None,
        description="Timestamp of candidate profile version used to compute rankings",
    )
    personalization_status: str = Field(
        default="completed",
        description=(
            "Current candidate personalization status (idle, processing, completed, failed)"
        ),
    )
