/**
 * AutofillFinalSubmissionSection for Phase 27.6 — User-Confirmed Submission & Verification.
 * Displays full final application summary, mandatory readiness checks, back-navigation
 * to edit prior steps, explicit server-side final confirmation, controlled ATS submission,
 * and post-submission verification outcomes (strictly distinguishing verified success
 * from failed, manual-intervention, and unknown/ambiguous outcomes).
 */

import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ExternalLink,
  FileCheck2,
  Loader2,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  AutofillError,
  confirmFinalSubmission,
  getFinalReview,
  submitConfirmedApplication,
} from '@/services/autofillService'
import type {
  FinalReviewResponse,
  SubmissionResultResponse,
} from '@/types/autofill'

interface AutofillFinalSubmissionSectionProps {
  sessionId: string
  sessionStatus: string
  onNavigateTab: (tab: 'mappings' | 'fields' | 'execution' | 'questions') => void
  onSessionStatusChanged?: (
    status: string,
    submission?: SubmissionResultResponse | null
  ) => void
}

function formatAnswerValue(val: unknown): string {
  if (val === null || val === undefined || val === '') return 'Unanswered'
  if (Array.isArray(val)) return val.join(', ')
  if (typeof val === 'boolean') return val ? 'Yes' : 'No'
  return String(val)
}

function getLifecycleDisplay(
  review: FinalReviewResponse | null,
  submitting: boolean
): { label: string; tone: 'default' | 'secondary' | 'destructive' | 'outline' } {
  if (submitting) {
    return { label: 'Submission in progress', tone: 'secondary' }
  }
  const sub = review?.submission
  if (sub) {
    switch (sub.verification_status) {
      case 'submitted_verified':
        return { label: 'Submission verified', tone: 'default' }
      case 'submission_failed':
        return { label: 'Submission failed', tone: 'destructive' }
      case 'manual_intervention_required':
        return { label: 'Manual intervention required', tone: 'destructive' }
      case 'verification_pending':
      case 'submission_unknown':
        return { label: 'Submission outcome unknown', tone: 'destructive' }
      case 'submitting':
        return { label: 'Submission in progress', tone: 'secondary' }
      default:
        break
    }
  }
  if (review?.confirmation?.confirmed) {
    return { label: 'Ready for submission', tone: 'default' }
  }
  if (review?.readiness?.ready) {
    return { label: 'Ready for confirmation', tone: 'secondary' }
  }
  return { label: 'Draft saved', tone: 'outline' }
}

export function AutofillFinalSubmissionSection({
  sessionId,
  sessionStatus,
  onNavigateTab,
  onSessionStatusChanged,
}: AutofillFinalSubmissionSectionProps) {
  const [finalReview, setFinalReview] =
    React.useState<FinalReviewResponse | null>(null)
  const [loading, setLoading] = React.useState(true)
  const [confirming, setConfirming] = React.useState(false)
  const [submitting, setSubmitting] = React.useState(false)
  const [ackExternal, setAckExternal] = React.useState(false)
  const [ackSummary, setAckSummary] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  const refreshReview = React.useCallback(async () => {
    try {
      const data = await getFinalReview(sessionId)
      setFinalReview(data)
      setError(null)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to load final submission review.'
      setError(msg)
    } finally {
      setLoading(false)
    }
  }, [sessionId])

  React.useEffect(() => {
    let active = true
    getFinalReview(sessionId)
      .then((data) => {
        if (!active) return
        setFinalReview(data)
        setError(null)
      })
      .catch((err: unknown) => {
        if (!active) return
        const msg =
          err instanceof AutofillError || err instanceof Error
            ? err.message
            : 'Failed to load final submission review.'
        setError(msg)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [sessionId])

  const handleConfirmSubmission = async () => {
    if (!ackExternal || !ackSummary) {
      setError(
        'Please acknowledge both external submission and final review accuracy before confirming.'
      )
      return
    }
    setConfirming(true)
    setError(null)
    try {
      const conf = await confirmFinalSubmission(sessionId, {
        acknowledge_external_submission: true,
        reviewed_summary_acknowledged: true,
      })
      onSessionStatusChanged?.(conf.status)
      await refreshReview()
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to confirm final submission.'
      setError(msg)
    } finally {
      setConfirming(false)
    }
  }

  const handleSubmitApplication = async () => {
    const confirmationId = finalReview?.confirmation?.confirmation_id
    if (!finalReview?.confirmation?.confirmed || !confirmationId) {
      setError('Explicit server confirmation is required prior to submission.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const result = await submitConfirmedApplication(sessionId, {
        confirmation_id: confirmationId,
      })
      onSessionStatusChanged?.(result.status, result)
      await refreshReview()
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'External application submission failed.'
      setError(msg)
      await refreshReview()
    } finally {
      setSubmitting(false)
    }
  }

  if (loading) {
    return (
      <div
        className="rounded-lg border border-border p-6 flex items-center justify-center gap-2 text-xs text-muted-foreground"
        data-testid="final-review-loading"
      >
        <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden="true" />
        <span>Validating readiness and loading final submission review...</span>
      </div>
    )
  }

  if (!finalReview) {
    return (
      <div
        role="alert"
        data-testid="final-review-error"
        className="rounded-lg border border-destructive/30 bg-destructive/10 p-4 text-xs text-destructive flex items-center justify-between gap-2"
      >
        <span>{error || 'Final review details are unavailable.'}</span>
        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => {
            setLoading(true)
            void refreshReview()
          }}
        >
          Retry
        </Button>
      </div>
    )
  }

  const lifecycle = getLifecycleDisplay(finalReview, submitting)
  const sub = finalReview.submission
  const isVerifiedSubmitted =
    sub?.submitted_verified || sessionStatus === 'submitted_verified'
  const isUnknownOrManual =
    sub?.verification_status === 'submission_unknown' ||
    sub?.verification_status === 'verification_pending' ||
    sub?.verification_status === 'manual_intervention_required' ||
    sessionStatus === 'submission_uncertain'
  const isCancelled = sessionStatus === 'cancelled'
  const canConfirm =
    finalReview.readiness.ready &&
    !finalReview.confirmation.confirmed &&
    !isVerifiedSubmitted &&
    !isUnknownOrManual &&
    !isCancelled &&
    !confirming &&
    !submitting
  const canSubmit =
    finalReview.readiness.ready &&
    finalReview.confirmation.confirmed &&
    !isVerifiedSubmitted &&
    !isUnknownOrManual &&
    !isCancelled &&
    !submitting &&
    !confirming

  return (
    <div className="space-y-4" data-testid="autofill-final-submission-section">
      {/* Header Summary & Lifecycle State */}
      <div className="rounded-lg border border-border bg-card p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h4 className="text-sm font-bold text-foreground">
              {finalReview.job_title} — {finalReview.company}
            </h4>
            <a
              href={finalReview.application_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-primary hover:underline inline-flex items-center gap-1 mt-0.5 break-all"
            >
              {finalReview.application_url}
              <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
            </a>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <Badge
              variant={lifecycle.tone}
              className="text-xs"
              data-testid="submission-lifecycle-badge"
            >
              {lifecycle.label}
            </Badge>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-7 text-xs"
              disabled={submitting || confirming}
              onClick={() => void refreshReview()}
            >
              <RefreshCw className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              Refresh
            </Button>
          </div>
        </div>

        {/* External Submission Warning */}
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-xs text-amber-800 dark:text-amber-200 flex items-start gap-2">
          <ShieldAlert className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
          <span>{finalReview.external_submission_warning}</span>
        </div>
      </div>

      {/* Submission Progress Banner */}
      {submitting && (
        <div
          role="status"
          data-testid="submission-in-progress-banner"
          className="rounded-lg border border-primary/20 bg-primary/5 p-3 text-xs flex items-center gap-2 text-foreground"
        >
          <Loader2 className="h-4 w-4 animate-spin text-primary shrink-0" aria-hidden="true" />
          <span>
            Submitting confirmed application to {finalReview.company} and verifying external confirmation evidence...
          </span>
        </div>
      )}

      {/* Error Alert */}
      {error && (
        <div
          role="alert"
          data-testid="submission-error-alert"
          className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive flex items-start gap-2"
        >
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {/* Verification Outcome Card (Never shows false success!) */}
      {sub && sub.verification_status !== 'pending' && sub.verification_status !== 'submitting' && (
        <div
          data-testid="submission-verification-result"
          className={`rounded-lg border p-3.5 text-xs space-y-2 ${
            sub.submitted_verified
              ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-900 dark:text-emerald-200'
              : sub.verification_status === 'manual_intervention_required' ||
                sub.verification_status === 'submission_unknown' ||
                sub.verification_status === 'verification_pending'
              ? 'border-amber-500/40 bg-amber-500/10 text-amber-900 dark:text-amber-200'
              : 'border-destructive/40 bg-destructive/10 text-destructive'
          }`}
        >
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-start gap-2">
              {sub.submitted_verified ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              ) : (
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
              )}
              <div>
                <p className="font-semibold">{sub.message}</p>
                {sub.submitted_verified && sub.confirmation_reference && (
                  <p className="mt-1 font-medium" data-testid="submission-confirmation-ref">
                    Confirmation Reference: {sub.confirmation_reference}
                  </p>
                )}
                {sub.manual_intervention_reason && (
                  <p className="mt-1">Action Needed: {sub.manual_intervention_reason}</p>
                )}
              </div>
            </div>
            <Badge variant="outline" className="text-[10px]">
              {sub.verification_status}
            </Badge>
          </div>

          {sub.evidence.length > 0 && (
            <ul className="list-disc pl-5 space-y-0.5 opacity-90">
              {sub.evidence.map((ev, idx) => (
                <li key={idx}>{ev}</li>
              ))}
            </ul>
          )}

          {sub.errors.length > 0 && (
            <ul className="list-disc pl-5 space-y-0.5 font-medium">
              {sub.errors.map((errMsg, idx) => (
                <li key={idx}>{errMsg}</li>
              ))}
            </ul>
          )}

          {sub.submitted_verified && sub.application_id && (
            <div className="pt-1">
              <Link
                to="/dashboard"
                className="font-semibold underline hover:opacity-80"
                data-testid="submission-tracked-link"
              >
                View Tracked Application in Dashboard
              </Link>
            </div>
          )}
        </div>
      )}

      {/* Readiness Checklist */}
      <div className="rounded-lg border border-border bg-card p-3.5 space-y-2.5 text-xs">
        <div className="flex items-center justify-between gap-2">
          <p className="font-semibold text-foreground flex items-center gap-1.5">
            <ShieldCheck className="h-4 w-4 text-primary" aria-hidden="true" />
            Submission Readiness Checklist
          </p>
          <Badge variant={finalReview.readiness.ready ? 'default' : 'secondary'}>
            {finalReview.readiness.ready ? 'All Checks Passed' : 'Action Required'}
          </Badge>
        </div>

        {finalReview.readiness.blocking_reasons.length > 0 && (
          <div
            className="rounded border border-rose-500/30 bg-rose-500/5 p-2.5 space-y-1 text-rose-700 dark:text-rose-300"
            data-testid="readiness-blocking-reasons"
          >
            <p className="font-semibold">Blocking Issues:</p>
            <ul className="list-disc pl-5 space-y-0.5">
              {finalReview.readiness.blocking_reasons.map((reason, idx) => (
                <li key={idx}>{reason}</li>
              ))}
            </ul>
          </div>
        )}

        {finalReview.readiness.warnings.length > 0 && (
          <div
            className="rounded border border-amber-500/30 bg-amber-500/5 p-2.5 space-y-1 text-amber-800 dark:text-amber-300"
            data-testid="readiness-warnings"
          >
            <p className="font-semibold">Warnings:</p>
            <ul className="list-disc pl-5 space-y-0.5">
              {finalReview.readiness.warnings.map((warn, idx) => (
                <li key={idx}>{warn}</li>
              ))}
            </ul>
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
          {finalReview.readiness.checks.map((c) => (
            <div
              key={c.check}
              className="flex items-center gap-2 rounded border border-border/60 px-2.5 py-1.5"
            >
              {c.passed ? (
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 shrink-0" aria-hidden="true" />
              ) : c.severity === 'warning' ? (
                <AlertTriangle className="h-3.5 w-3.5 text-amber-600 shrink-0" aria-hidden="true" />
              ) : (
                <AlertCircle className="h-3.5 w-3.5 text-rose-600 shrink-0" aria-hidden="true" />
              )}
              <span className="text-muted-foreground">{c.message}</span>
            </div>
          ))}
        </div>

        {/* Return to edit previous steps */}
        {!isVerifiedSubmitted && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              onClick={() => onNavigateTab('questions')}
            >
              <ArrowLeft className="mr-1.5 h-3 w-3" aria-hidden="true" />
              Edit Screening Answers
            </Button>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 text-xs"
              onClick={() => onNavigateTab('mappings')}
            >
              <ArrowLeft className="mr-1.5 h-3 w-3" aria-hidden="true" />
              Review Form Mappings
            </Button>
          </div>
        )}
      </div>

      {/* Candidate Info, Resume & Screening Answers Summary */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
        <div className="rounded-lg border border-border bg-card p-3.5 space-y-1.5">
          <p className="font-semibold text-foreground">Candidate Information</p>
          <p className="text-muted-foreground">
            Name:{' '}
            <span className="text-foreground font-medium">
              {finalReview.candidate_summary.full_name || '—'}
            </span>
          </p>
          <p className="text-muted-foreground">
            Email:{' '}
            <span className="text-foreground font-medium">
              {finalReview.candidate_summary.email || '—'}
            </span>
          </p>
          <p className="text-muted-foreground">
            Phone:{' '}
            <span className="text-foreground font-medium">
              {finalReview.candidate_summary.phone || '—'}
            </span>
          </p>
          <p className="text-muted-foreground">
            Location:{' '}
            <span className="text-foreground font-medium">
              {finalReview.candidate_summary.location || '—'}
            </span>
          </p>
          <p className="text-muted-foreground">
            Profile Counts: {finalReview.candidate_summary.experience_count} experience ·{' '}
            {finalReview.candidate_summary.education_count} education ·{' '}
            {finalReview.candidate_summary.skills_count} skills
          </p>
        </div>

        <div className="rounded-lg border border-border bg-card p-3.5 space-y-2">
          <p className="font-semibold text-foreground flex items-center gap-1.5">
            <FileCheck2 className="h-4 w-4 text-primary" aria-hidden="true" />
            Resume & Required Fields
          </p>
          <p className="text-muted-foreground">
            Resume:{' '}
            <span className="text-foreground font-medium">
              {finalReview.resume_attachment.filename || 'None attached'}
            </span>{' '}
            ({finalReview.resume_attachment.status})
          </p>
          {finalReview.required_fields.length > 0 && (
            <ul className="space-y-1 text-[11px] text-muted-foreground max-h-28 overflow-y-auto">
              {finalReview.required_fields.map((rf) => (
                <li key={rf.field_key} className="flex items-center justify-between gap-2">
                  <span className="truncate">{rf.label}</span>
                  <Badge variant={rf.populated && rf.confirmed ? 'secondary' : 'outline'}>
                    {rf.populated && rf.confirmed ? 'Ready' : 'Incomplete'}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* Screening Questions & Confirmed Answers */}
      {finalReview.screening_answers.length > 0 && (
        <div className="rounded-lg border border-border bg-card p-3.5 space-y-2 text-xs">
          <p className="font-semibold text-foreground">
            Screening Questions & Answers ({finalReview.screening_answers.length})
          </p>
          <div className="space-y-1.5">
            {finalReview.screening_answers.map((q) => (
              <div
                key={q.field_key}
                className="flex flex-wrap items-center justify-between gap-2 rounded border border-border/60 px-2.5 py-1.5"
              >
                <div className="min-w-0">
                  <span className="font-medium text-foreground">{q.question_text}</span>
                  <span className="block text-[11px] text-muted-foreground">
                    {formatAnswerValue(q.answer)}
                  </span>
                </div>
                <Badge variant={q.confirmed ? 'default' : 'outline'} className="text-[10px]">
                  {q.confirmed ? 'Confirmed' : 'Unconfirmed'}
                </Badge>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Explicit Confirmation & Controlled Submission Controls */}
      {!isVerifiedSubmitted && !isCancelled && !isUnknownOrManual && (
        <div className="rounded-lg border border-primary/30 bg-primary/5 p-4 space-y-3 text-xs">
          {!finalReview.confirmation.confirmed ? (
            <>
              <p className="font-semibold text-foreground">
                Step 1: Explicit Candidate Confirmation
              </p>
              <label className="flex items-start gap-2 cursor-pointer text-foreground">
                <input
                  type="checkbox"
                  checked={ackSummary}
                  disabled={!finalReview.readiness.ready || confirming}
                  onChange={(e) => setAckSummary(e.target.checked)}
                  data-testid="ack-summary-checkbox"
                />
                <span>
                  I have reviewed my candidate details, attached resume, and screening answers above.
                </span>
              </label>
              <label className="flex items-start gap-2 cursor-pointer text-foreground">
                <input
                  type="checkbox"
                  checked={ackExternal}
                  disabled={!finalReview.readiness.ready || confirming}
                  onChange={(e) => setAckExternal(e.target.checked)}
                  data-testid="ack-external-checkbox"
                />
                <span>
                  I authorize CareerLens to submit this application directly to {finalReview.company}.
                </span>
              </label>
              <Button
                type="button"
                size="sm"
                disabled={!canConfirm || !ackExternal || !ackSummary}
                onClick={() => void handleConfirmSubmission()}
                data-testid="confirm-final-submission-btn"
              >
                {confirming ? (
                  <>
                    <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    Recording Confirmation...
                  </>
                ) : (
                  <>
                    <ShieldCheck className="mr-2 h-3.5 w-3.5" aria-hidden="true" />
                    Confirm Final Application
                  </>
                )}
              </Button>
            </>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-semibold text-emerald-700 dark:text-emerald-300 flex items-center gap-1.5">
                  <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  Server Confirmation Active (ID: {finalReview.confirmation.confirmation_id?.slice(0, 8)}…)
                </p>
                {finalReview.confirmation.confirmed_at && (
                  <span className="text-[11px] text-muted-foreground">
                    Confirmed at {new Date(finalReview.confirmation.confirmed_at).toLocaleString()}
                  </span>
                )}
              </div>

              <Button
                type="button"
                size="sm"
                disabled={!canSubmit}
                onClick={() => void handleSubmitApplication()}
                data-testid="submit-external-application-btn"
              >
                {submitting ? (
                  <>
                    <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    Submitting & Verifying...
                  </>
                ) : (
                  <>
                    <Send className="mr-2 h-3.5 w-3.5" aria-hidden="true" />
                    Submit Confirmed Application
                  </>
                )}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
