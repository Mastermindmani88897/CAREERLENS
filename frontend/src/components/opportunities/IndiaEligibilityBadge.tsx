/**
 * IndiaEligibilityBadge Component.
 * Visually distinguishes verified India-eligible roles (India Eligible / India Remote),
 * unverified eligibility (Eligibility Unverified), and verified foreign-only restrictions
 * without misrepresenting unverified listings as India-eligible.
 */

import { AlertTriangle, CheckCircle2, Globe, HelpCircle } from 'lucide-react'

import { cn } from '@/lib/utils'
import type { IndiaEligibilityStatus, WorkMode } from '@/types/opportunity'

interface IndiaEligibilityBadgeProps {
  status?: IndiaEligibilityStatus | null
  indiaEligible?: boolean
  workMode?: WorkMode
  remoteScope?: string | null
  evidence?: string | null
  className?: string
}

export function IndiaEligibilityBadge({
  status,
  indiaEligible,
  workMode,
  remoteScope,
  evidence,
  className,
}: IndiaEligibilityBadgeProps) {
  const effectiveStatus: IndiaEligibilityStatus | null =
    status ||
    (indiaEligible === true
      ? 'india_eligible_verified'
      : indiaEligible === false
      ? 'eligibility_unknown'
      : null)

  if (!effectiveStatus) {
    return null
  }

  const isRemoteIndia =
    effectiveStatus === 'india_eligible_verified' &&
    (workMode === 'remote' || remoteScope === 'india' || remoteScope === 'global')

  if (effectiveStatus === 'india_eligible_verified') {
    const label = isRemoteIndia ? 'India Remote' : 'India Eligible'
    const Icon = isRemoteIndia ? Globe : CheckCircle2
    return (
      <span
        role="status"
        title={evidence || 'Verified open to candidates residing in India.'}
        aria-label={`Country eligibility: ${label}`}
        className={cn(
          'inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300',
          className
        )}
      >
        <Icon className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span>{label}</span>
      </span>
    )
  }

  if (effectiveStatus === 'india_ineligible_verified') {
    return (
      <span
        role="status"
        title={evidence || 'Restricted to locations or work authorization outside India.'}
        aria-label="Country eligibility: Not Eligible in India"
        className={cn(
          'inline-flex items-center gap-1 rounded-full border border-rose-500/30 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-rose-700 dark:text-rose-300',
          className
        )}
      >
        <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden="true" />
        <span>Not Eligible in India</span>
      </span>
    )
  }

  return (
    <span
      role="status"
      title={
        evidence ||
        'India residency eligibility could not be verified from listing metadata.'
      }
      aria-label="Country eligibility: Eligibility Unverified"
      className={cn(
        'inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-amber-800 dark:text-amber-300',
        className
      )}
    >
      <HelpCircle className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>Eligibility Unverified</span>
    </span>
  )
}
