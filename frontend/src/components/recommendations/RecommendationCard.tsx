/**
 * RecommendationCard component for Phase 20 Recommendations.
 * Renders an opportunity overview card with structured metadata, badges, plain-text snippets,
 * a neutral semantic similarity indicator (raw vector cosine alignment in [-1.0, 1.0]),
 * and backend-calculated hybrid match scores and eligibility badges when evaluated.
 * Never uses dangerouslySetInnerHTML or artificial client-side scores.
 */

import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  Briefcase,
  Building2,
  Calendar,
  DollarSign,
  HelpCircle,
  MapPin,
  RefreshCw,
  Sparkles,
  Target,
} from 'lucide-react'

import { EligibilityBadge } from '@/components/matching/EligibilityBadge'
import { IndiaEligibilityBadge } from '@/components/opportunities/IndiaEligibilityBadge'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import type { MatchSummaryResponse } from '@/types/matching'
import type { SemanticOpportunityItem } from '@/types/recommendation'

interface RecommendationCardProps {
  item: SemanticOpportunityItem
  matchSummary?: MatchSummaryResponse
  onEvaluate?: (opportunityId: string, semanticSimilarity?: number) => void
  isEvaluating?: boolean
}

/**
 * Format raw cosine similarity into a neutral display score.
 * Explains vector text similarity without presenting hiring probabilities.
 */
function formatSemanticScore(similarity: number | null | undefined): {
  label: string
  text: string
  ariaLabel: string
} {
  if (similarity === null || similarity === undefined || Number.isNaN(similarity)) {
    return {
      label: 'Alignment: N/A',
      text: 'Semantic alignment score is unavailable for this listing.',
      ariaLabel: 'Semantic alignment not available',
    }
  }

  const rounded = similarity.toFixed(2)

  if (similarity <= 0) {
    return {
      label: `Cosine: ${rounded} (Low)`,
      text: `Raw cosine similarity: ${rounded}. Indicates low or orthogonal semantic alignment between candidate profile and opportunity text.`,
      ariaLabel: `Low semantic alignment with cosine score of ${rounded}`,
    }
  }

  return {
    label: `Cosine: +${rounded}`,
    text: `Raw cosine similarity: +${rounded}. Reflects semantic vector alignment between your profile and this listing. Does not evaluate hiring eligibility or qualifications.`,
    ariaLabel: `Semantic alignment cosine score of plus ${rounded}`,
  }
}

export function RecommendationCard({
  item,
  matchSummary,
  onEvaluate,
  isEvaluating = false,
}: RecommendationCardProps) {
  // Format opportunity type badges
  const typeBadgeVariant =
    item.opportunity_type === 'hackathon'
      ? 'secondary'
      : item.opportunity_type === 'internship'
      ? 'outline'
      : 'default'

  // Format compensation
  const formatSalary = () => {
    if (!item.salary_min && !item.salary_max) return null
    const curr = item.salary_currency || 'USD'
    if (item.salary_min && item.salary_max) {
      return `${curr} ${item.salary_min.toLocaleString('en-US')} - ${item.salary_max.toLocaleString('en-US')}`
    }
    if (item.salary_min) {
      return `${curr} ${item.salary_min.toLocaleString('en-US')}+`
    }
    return `Up to ${curr} ${item.salary_max?.toLocaleString('en-US')}`
  }

  // Format location
  const locationText =
    [
      item.location_city,
      item.location_state,
      item.location_country,
    ]
      .filter(Boolean)
      .join(', ') ||
    item.work_location ||
    ''

  // Format experience requirement
  const formatExperience = () => {
    if (
      item.min_experience_years === null &&
      item.max_experience_years === null
    ) {
      return null
    }
    if (
      item.min_experience_years !== null &&
      item.max_experience_years !== null
    ) {
      return `${item.min_experience_years}–${item.max_experience_years} yrs exp`
    }
    if (item.min_experience_years !== null) {
      return `${item.min_experience_years}+ yrs exp`
    }
    return `Up to ${item.max_experience_years} yrs exp`
  }

  const salaryDisplay = formatSalary()
  const expDisplay = formatExperience()
  const scoreInfo = formatSemanticScore(item.semantic_similarity)

  // Skills chips preview (up to 4)
  const skillsList = item.required_skills || []
  const previewSkills = skillsList.slice(0, 4)
  const remainingSkillsCount = skillsList.length - previewSkills.length

  const matchPercentage = matchSummary
    ? Math.round(matchSummary.final_score * 100)
    : item.match_score !== null && item.match_score !== undefined
    ? Math.round(item.match_score * 100)
    : null
  const displayEligibility =
    matchSummary?.eligibility_status ?? item.eligibility_status ?? null
  const matchedSkills = item.matched_skills ?? []
  const missingSkills = item.missing_skills ?? []
  const partiallyMatchingSkills = item.partially_matching_skills ?? []
  const primaryReason = item.match_reasons?.[0] ?? null

  return (
    <Card className="flex flex-col h-full hover:border-primary/50 transition-colors duration-200">
      <CardHeader className="pb-3">
        <div className="flex items-start justify-between gap-2">
          <div className="flex-1">
            <div className="flex items-center gap-2 mb-1.5 flex-wrap">
              <Badge variant={typeBadgeVariant} className="capitalize">
                {item.opportunity_type.replace('_', ' ')}
              </Badge>
              <Badge variant="outline" className="capitalize">
                {item.work_mode}
              </Badge>
              {item.employment_type && (
                <Badge variant="secondary" className="capitalize text-xs">
                  {item.employment_type}
                </Badge>
              )}
              <IndiaEligibilityBadge
                status={item.india_eligibility_status}
                indiaEligible={item.india_eligible}
                workMode={item.work_mode}
                remoteScope={item.remote_scope}
                evidence={item.eligibility_evidence}
              />

              {/* Semantic Similarity Neutral Badge */}
              <div
                className="inline-flex items-center gap-1 rounded-md bg-secondary/80 px-2 py-0.5 text-xs font-medium text-secondary-foreground"
                title={scoreInfo.text}
                aria-label={scoreInfo.ariaLabel}
              >
                <Sparkles className="h-3 w-3 text-primary shrink-0" aria-hidden="true" />
                <span>{scoreInfo.label}</span>
                <span className="sr-only">({scoreInfo.text})</span>
                <HelpCircle className="h-3 w-3 text-muted-foreground/70 shrink-0" aria-hidden="true" />
              </div>

              {/* Hybrid Match Score & Eligibility Badge */}
              {matchPercentage !== null && (
                <div className="flex items-center gap-1.5 flex-wrap">
                  <span
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-bold bg-primary/10 text-primary border border-primary/20"
                    title={`Backend hybrid match score: ${matchPercentage}%. Ranking aid only.`}
                  >
                    <Target className="h-3 w-3" />
                    <span>{matchPercentage}% Match</span>
                  </span>
                  {displayEligibility && <EligibilityBadge status={displayEligibility} />}
                </div>
              )}
            </div>

            <CardTitle className="text-lg font-bold line-clamp-1">
              <Link
                to={`/opportunities/${item.id}`}
                className="hover:text-primary transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
              >
                {item.title}
              </Link>
            </CardTitle>

            <div className="flex items-center gap-1.5 text-sm font-medium text-muted-foreground mt-1">
              <Building2 className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="line-clamp-1">{item.company}</span>
            </div>
          </div>
        </div>
      </CardHeader>

      <CardContent className="flex-1 pb-4 space-y-3">
        {/* Meta badges / rows */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs text-muted-foreground">
          {locationText && (
            <div className="flex items-center gap-1.5 line-clamp-1">
              <MapPin className="h-3.5 w-3.5 shrink-0 text-primary/70" aria-hidden="true" />
              <span>{locationText}</span>
            </div>
          )}

          {salaryDisplay && (
            <div className="flex items-center gap-1.5 line-clamp-1 font-medium text-foreground">
              <DollarSign className="h-3.5 w-3.5 shrink-0 text-emerald-500" aria-hidden="true" />
              <span>{salaryDisplay}</span>
            </div>
          )}

          {expDisplay && (
            <div className="flex items-center gap-1.5 line-clamp-1">
              <Briefcase className="h-3.5 w-3.5 shrink-0 text-primary/70" aria-hidden="true" />
              <span>{expDisplay}</span>
            </div>
          )}

          {item.application_deadline && (
            <div className="flex items-center gap-1.5 line-clamp-1">
              <Calendar className="h-3.5 w-3.5 shrink-0 text-amber-500" aria-hidden="true" />
              <span>Deadline: {item.application_deadline}</span>
            </div>
          )}
        </div>

        {/* Text snippet - Plain text, no HTML */}
        <p className="text-xs text-muted-foreground line-clamp-2 leading-relaxed">
          {item.description}
        </p>

        {/* Required skills preview */}
        {previewSkills.length > 0 && (
          <div className="flex flex-wrap gap-1.5 pt-1">
            {previewSkills.map((skill, idx) => (
              <span
                key={`${skill}-${idx}`}
                className="inline-flex items-center rounded-md bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground"
              >
                {skill}
              </span>
            ))}
            {remainingSkillsCount > 0 && (
              <span className="inline-flex items-center rounded-md bg-muted/60 px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                +{remainingSkillsCount} more
              </span>
            )}
          </div>
        )}

        {/* Personalized Skill Match & Gap Summary */}
        {(matchedSkills.length > 0 ||
          partiallyMatchingSkills.length > 0 ||
          missingSkills.length > 0 ||
          primaryReason) && (
          <div className="rounded-lg border border-border/60 bg-muted/30 p-2.5 space-y-1.5 text-[11px]">
            {primaryReason && (
              <p className="font-medium text-foreground">{primaryReason}</p>
            )}
            {matchedSkills.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-emerald-700 dark:text-emerald-400 font-semibold">
                  Matched:
                </span>
                {matchedSkills.slice(0, 4).map((skill) => (
                  <span
                    key={`m-${skill}`}
                    className="rounded bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 px-1.5 py-0.5 font-medium"
                  >
                    {skill}
                  </span>
                ))}
              </div>
            )}
            {partiallyMatchingSkills.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-sky-700 dark:text-sky-400 font-semibold">
                  Related:
                </span>
                {partiallyMatchingSkills.slice(0, 2).map((entry) => (
                  <span
                    key={`p-${entry}`}
                    className="rounded bg-sky-500/10 text-sky-700 dark:text-sky-300 px-1.5 py-0.5 font-medium"
                  >
                    {entry}
                  </span>
                ))}
              </div>
            )}
            {missingSkills.length > 0 && (
              <div className="flex flex-wrap items-center gap-1">
                <span className="text-amber-700 dark:text-amber-400 font-semibold">
                  Gaps:
                </span>
                {missingSkills.slice(0, 3).map((skill) => (
                  <span
                    key={`g-${skill}`}
                    className="rounded bg-amber-500/10 text-amber-700 dark:text-amber-300 px-1.5 py-0.5 font-medium"
                  >
                    {skill}
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Warning chip if any returned in matchSummary */}
        {matchSummary?.eligibility_warnings && matchSummary.eligibility_warnings.length > 0 && (
          <div className="flex items-center gap-1.5 text-[11px] text-amber-700 dark:text-amber-400 bg-amber-500/10 px-2 py-1 rounded border border-amber-500/20">
            <AlertTriangle className="h-3 w-3 shrink-0" />
            <span>{matchSummary.eligibility_warnings.length} eligibility warning(s)</span>
          </div>
        )}
      </CardContent>

      <CardFooter className="pt-2 border-t border-border/60 flex items-center justify-between text-xs text-muted-foreground gap-2">
        <span>
          Posted{' '}
          {item.posted_date ||
            new Date(item.created_at).toLocaleDateString()}
        </span>

        <div className="flex items-center gap-2">
          {!matchSummary && onEvaluate && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onEvaluate(item.id, item.semantic_similarity)}
              disabled={isEvaluating}
              className="h-7 text-xs px-2"
            >
              <RefreshCw className={`mr-1 h-3 w-3 ${isEvaluating ? 'animate-spin' : ''}`} />
              Evaluate
            </Button>
          )}

          <Link
            to={`/opportunities/${item.id}`}
            className="font-medium text-primary hover:underline flex items-center gap-1"
          >
            <span>View Details</span>
            <span>&rarr;</span>
          </Link>
        </div>
      </CardFooter>
    </Card>
  )
}
