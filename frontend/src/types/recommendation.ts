/**
 * Phase 18 Recommendations Type Definitions.
 * Strictly reflects the backend Pydantic schemas:
 * - SemanticOpportunityItem from backend/app/schemas/recommendation.py
 * - OpportunityResponse / enums from backend/app/schemas/opportunity.py & backend/app/models/enums.py
 * - RecommendationListResponse from backend/app/schemas/recommendation.py
 */

import type { EligibilityStatus } from '@/types/matching'
import type {
  EducationLevel,
  EmploymentType,
  IndiaEligibilityScope,
  IndiaEligibilityStatus,
  OpportunityType,
  WorkMode,
} from '@/types/opportunity'

/**
 * Opportunity listing augmented with raw cosine semantic similarity score
 * and candidate-personalized match summary.
 */
export interface SemanticOpportunityItem {
  id: string
  title: string
  company: string
  description: string
  opportunity_type: OpportunityType
  employment_type: EmploymentType
  work_mode: WorkMode
  required_education_level: EducationLevel
  location_city: string | null
  location_state: string | null
  location_country: string | null
  eligible_countries?: string[]
  excluded_countries?: string[]
  work_location?: string | null
  remote_scope?: string | null
  india_eligible?: boolean
  india_eligibility_status?: IndiaEligibilityStatus
  eligibility_evidence?: string | null
  eligibility_source?: string | null
  salary_min: number | null
  salary_max: number | null
  salary_currency: string | null
  min_experience_years: number | null
  max_experience_years: number | null
  application_deadline: string | null // ISO date string (YYYY-MM-DD) or null
  job_url: string | null
  source: string
  source_id: string | null
  posted_date: string | null // ISO date string (YYYY-MM-DD) or null
  required_skills: string[] | null
  preferred_skills: string[] | null
  is_active: boolean
  created_at: string // ISO 8601 datetime string
  updated_at: string // ISO 8601 datetime string
  semantic_similarity: number // Raw cosine similarity in [-1.0, 1.0]
  match_score?: number | null
  eligibility_status?: EligibilityStatus | null
  matched_skills?: string[]
  missing_skills?: string[]
  partially_matching_skills?: string[]
  match_reasons?: string[]
  skill_gap_summary?: string | null
}

/**
 * Paginated collection of semantically retrieved opportunities.
 */
export interface RecommendationListResponse {
  items: SemanticOpportunityItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
  profile_updated_at?: string | null
  personalization_status?: string
}

/**
 * Filter parameters supported by the backend recommendations endpoint
 * GET /api/v1/recommendations/
 */
export interface RecommendationFilterParams {
  page?: number
  page_size?: number
  opportunity_type?: OpportunityType | ''
  work_mode?: WorkMode | ''
  employment_type?: EmploymentType | ''
  location?: string
  india_only?: boolean
  eligibility_scope?: IndiaEligibilityScope | ''
}
