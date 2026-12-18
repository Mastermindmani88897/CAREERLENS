/**
 * AutofillPreparationPanel for Phases 27.3 - 27.6.
 * Enables authenticated candidates to:
 * - Prepare an ATS autofill session
 * - Launch Playwright form inspection and review mappings/missing fields
 * - Execute automated form filling + resume attachment (without submitting)
 * - Review unanswered screening questions & confirm answers
 * - Run readiness checks, explicitly confirm submission, submit & verify confirmation
 * - Inspect filled, verified, skipped, and failed fields + cancel active sessions
 */

import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertCircle,
  AlertTriangle,
  Bot,
  CheckCircle2,
  ClipboardList,
  FileCheck2,
  Loader2,
  LogIn,
  Play,
  ShieldCheck,
  Sparkles,
  XCircle,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { AutofillFinalSubmissionSection } from '@/components/autofill/AutofillFinalSubmissionSection'
import { AutofillReviewSection } from '@/components/autofill/AutofillReviewSection'
import {
  AutofillError,
  applySingleOpportunity,
  applySingleOpportunityAnswers,
  cancelAutofillSession,
  executeAutofillSession,
  getAutofillCapabilities,
  getSingleApplicationState,
  inspectAutofillSession,
  listAutofillSessions,
  prepareApplicationPacket,
  prepareAutofillSession,
  savePreparationAnswers,
  verifyPortalSubmission,
} from '@/services/autofillService'
import type {
  ApplicationPreparationPacketResponse,
  ApplicationQuestion,
  AutofillCapabilitiesResponse,
  AutofillExecutionResponse,
  AutofillPreviewResponse,
  AutofillSessionResponse,
  ReviewSummary,
  ReviewSummaryResponse,
  SingleApplicationStateResponse,
  SubmissionResultResponse,
} from '@/types/autofill'

interface AutofillPreparationPanelProps {
  opportunityId: string
  jobUrl: string | null
  isAuthenticated: boolean
  onApplicationUpdated?: () => void
}

function formatMappedValue(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—'
  if (typeof val === 'string') return val
  if (typeof val === 'object' && val !== null && 'filename' in val) {
    return String((val as { filename?: unknown }).filename || 'Attached Resume')
  }
  return JSON.stringify(val)
}

function formatExecutionStatusLabel(status: string): string {
  switch (status) {
    case 'verified':
      return 'Verified'
    case 'filled':
      return 'Filled'
    case 'skipped_missing_value':
      return 'Skipped (Missing)'
    case 'skipped_uncertain_mapping':
      return 'Skipped (Uncertain)'
    case 'skipped_existing_value':
      return 'Skipped (Existing)'
    case 'skipped_unsupported':
      return 'Skipped (Unsupported)'
    case 'failed':
      return 'Failed'
    default:
      return status
  }
}

export function AutofillPreparationPanel({
  opportunityId,
  jobUrl,
  isAuthenticated,
  onApplicationUpdated,
}: AutofillPreparationPanelProps) {
  const [capabilities, setCapabilities] =
    React.useState<AutofillCapabilitiesResponse | null>(null)
  const [packet, setPacket] =
    React.useState<ApplicationPreparationPacketResponse | null>(null)
  const [prepAnswers, setPrepAnswers] = React.useState<Record<string, string>>(
    {}
  )
  const [prepNotes, setPrepNotes] = React.useState('')
  const [packetSaving, setPacketSaving] = React.useState(false)
  const [packetSavedMsg, setPacketSavedMsg] = React.useState<string | null>(
    null
  )
  const [preparingPacket, setPreparingPacket] = React.useState(false)
  const [singleAppState, setSingleAppState] =
    React.useState<SingleApplicationStateResponse | null>(null)
  const [singleApplying, setSingleApplying] = React.useState(false)
  const [singleAnswers, setSingleAnswers] = React.useState<Record<string, string>>({})
  const [savingSingleAnswers, setSavingSingleAnswers] = React.useState(false)
  const [verifyingPortal, setVerifyingPortal] = React.useState(false)
  const [cancellingActiveLock, setCancellingActiveLock] = React.useState(false)
  const [resumableSession, setResumableSession] =
    React.useState<AutofillSessionResponse | null>(null)
  const [session, setSession] = React.useState<AutofillSessionResponse | null>(
    null
  )
  const [preview, setPreview] = React.useState<AutofillPreviewResponse | null>(
    null
  )
  const [execution, setExecution] =
    React.useState<AutofillExecutionResponse | null>(null)
  const [reviewQuestions, setReviewQuestions] = React.useState<
    ApplicationQuestion[] | undefined
  >(undefined)
  const [reviewSummary, setReviewSummary] =
    React.useState<ReviewSummary | null>(null)
  const [activeTab, setActiveTab] = React.useState<
    'mappings' | 'fields' | 'execution' | 'questions' | 'final_submit'
  >('mappings')
  const [preparing, setPreparing] = React.useState(false)
  const [inspecting, setInspecting] = React.useState(false)
  const [executing, setExecuting] = React.useState(false)
  const [cancelling, setCancelling] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [lastFailedAction, setLastFailedAction] = React.useState<
    'inspect' | 'execute' | null
  >(null)

  React.useEffect(() => {
    if (!isAuthenticated || !opportunityId) return
    let mounted = true
    Promise.all([
      getAutofillCapabilities().catch(() => null),
      listAutofillSessions(opportunityId).catch(() => null),
    ]).then(([caps, sessList]) => {
      if (!mounted) return
      if (caps) setCapabilities(caps)
      if (sessList && sessList.items.length > 0) {
        setResumableSession(sessList.items[0])
      }
    })
    return () => {
      mounted = false
    }
  }, [isAuthenticated, opportunityId])

  // Poll backend for asynchronous outbound worker job progress while active
  React.useEffect(() => {
    const jobStatus = singleAppState?.worker_job_status
    if (
      !isAuthenticated ||
      !singleAppState?.session_id ||
      (jobStatus !== 'queued' && jobStatus !== 'claimed' && jobStatus !== 'running')
    ) {
      return
    }
    const timer = window.setInterval(() => {
      void getSingleApplicationState(singleAppState.session_id)
        .then((nextState) => {
          setSingleAppState(nextState)
          setSingleAnswers((prev) => ({ ...(nextState.saved_answers || {}), ...prev }))
          if (nextState.workflow_stage === 'submitted_verified') {
            onApplicationUpdated?.()
          }
        })
        .catch(() => {
          // Transient poll errors are tolerated cleanly on next interval
        })
    }, 1800)
    return () => window.clearInterval(timer)
  }, [
    isAuthenticated,
    singleAppState?.session_id,
    singleAppState?.worker_job_status,
    onApplicationUpdated,
  ])

  if (!jobUrl) {
    return null
  }

  const handlePreparePacket = async () => {
    setPreparingPacket(true)
    setError(null)
    setPacketSavedMsg(null)
    try {
      const result = await prepareApplicationPacket(opportunityId, {
        saveApplicationDraft: true,
      })
      setPacket(result)
      setPrepAnswers(result.saved_answers || {})
      setPrepNotes(result.preparation_notes || '')
      setResumableSession(null)
      onApplicationUpdated?.()
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to prepare application packet.'
      setError(msg)
    } finally {
      setPreparingPacket(false)
    }
  }

  const handleSavePreparationAnswers = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!packet) return
    setPacketSaving(true)
    setError(null)
    setPacketSavedMsg(null)
    try {
      const updated = await savePreparationAnswers(
        packet.session_id,
        prepAnswers,
        prepNotes
      )
      setPacket(updated)
      setPrepAnswers(updated.saved_answers || {})
      setPrepNotes(updated.preparation_notes || '')
      setPacketSavedMsg(
        'Prepared answers saved as a draft (application not submitted).'
      )
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to save preparation answers.'
      setError(msg)
    } finally {
      setPacketSaving(false)
    }
  }

  const handleResumeSession = () => {
    if (!resumableSession) return
    setSession(resumableSession)
    if (resumableSession.preview && resumableSession.detected_fields) {
      setPreview({
        session_id: resumableSession.id,
        opportunity_id: resumableSession.opportunity_id,
        ats_provider: resumableSession.ats_provider,
        target_url: resumableSession.target_url,
        page_title: resumableSession.page_title,
        status: resumableSession.status,
        form_detected: Boolean(resumableSession.form_detected),
        inspected_at: resumableSession.inspected_at,
        detected_fields: resumableSession.detected_fields,
        field_mappings: resumableSession.field_mappings || [],
        uncertain_mappings: resumableSession.uncertain_mappings || [],
        missing_required_fields: resumableSession.missing_required_fields || [],
        summary: resumableSession.preview,
        notes: [],
        expires_at: resumableSession.expires_at,
      })
    }
    setReviewQuestions(resumableSession.questions)
    setReviewSummary(resumableSession.review_summary ?? null)
    setResumableSession(null)
  }

  const handleApplySingleOpportunity = async () => {
    setSingleApplying(true)
    setError(null)
    try {
      const state = await applySingleOpportunity(opportunityId, {
        allowDirectCareer: true,
        openInteractive: true,
      })
      setSingleAppState(state)
      setSingleAnswers(state.saved_answers || {})
      setResumableSession(null)
      onApplicationUpdated?.()
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to start external application workflow.'
      setError(msg)
    } finally {
      setSingleApplying(false)
    }
  }

  const handleApplySingleAnswers = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!singleAppState) return
    setSavingSingleAnswers(true)
    setError(null)
    try {
      const updated = await applySingleOpportunityAnswers(
        singleAppState.session_id,
        singleAnswers
      )
      setSingleAppState(updated)
      setSingleAnswers(updated.saved_answers || {})
      onApplicationUpdated?.()
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to apply user-supplied answers.'
      setError(msg)
    } finally {
      setSavingSingleAnswers(false)
    }
  }

  const handleVerifyPortalSubmission = async () => {
    if (!singleAppState) return
    setVerifyingPortal(true)
    setError(null)
    try {
      const updated = await verifyPortalSubmission(singleAppState.session_id)
      setSingleAppState(updated)
      if (updated.workflow_stage === 'submitted_verified') {
        onApplicationUpdated?.()
      }
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Unable to verify employer submission.'
      setError(msg)
    } finally {
      setVerifyingPortal(false)
    }
  }

  const handleCancelConflictingActive = async () => {
    const active = capabilities?.active_session
    if (!active) return
    setCancellingActiveLock(true)
    setError(null)
    try {
      await cancelAutofillSession(active.session_id)
      const caps = await getAutofillCapabilities().catch(() => null)
      if (caps) setCapabilities(caps)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to cancel active session.'
      setError(msg)
    } finally {
      setCancellingActiveLock(false)
    }
  }

  const handlePrepare = async () => {
    setPreparing(true)
    setError(null)
    setLastFailedAction(null)
    try {
      const prepared = await prepareAutofillSession(opportunityId)
      setSession(prepared)
      if (prepared.preview && prepared.detected_fields) {
        setPreview({
          session_id: prepared.id,
          opportunity_id: prepared.opportunity_id,
          ats_provider: prepared.ats_provider,
          target_url: prepared.target_url,
          page_title: prepared.page_title,
          status: prepared.status,
          form_detected: Boolean(prepared.form_detected),
          inspected_at: prepared.inspected_at,
          detected_fields: prepared.detected_fields,
          field_mappings: prepared.field_mappings || [],
          uncertain_mappings: prepared.uncertain_mappings || [],
          missing_required_fields: prepared.missing_required_fields || [],
          summary: prepared.preview,
          notes: [],
          expires_at: prepared.expires_at,
        })
      } else {
        setPreview(null)
      }
      setExecution(null)
      setReviewQuestions(prepared.questions)
      setReviewSummary(prepared.review_summary ?? null)
      setActiveTab('mappings')
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to prepare autofill session.'
      setError(msg)
    } finally {
      setPreparing(false)
    }
  }

  const handleInspect = async () => {
    if (!session) return
    setInspecting(true)
    setError(null)
    setLastFailedAction(null)
    try {
      const result = await inspectAutofillSession(session.id)
      setPreview(result)
      setExecution(null)
      setReviewQuestions(undefined)
      setReviewSummary(null)
      setActiveTab('mappings')
      setSession((prev) =>
        prev ? { ...prev, status: result.status } : prev
      )
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'External form inspection failed.'
      setError(msg)
      setLastFailedAction('inspect')
    } finally {
      setInspecting(false)
    }
  }

  const handleExecuteAutofill = async (force = false) => {
    if (!session) return
    setExecuting(true)
    setError(null)
    setLastFailedAction(null)
    try {
      const result = await executeAutofillSession(session.id, { force })
      setExecution(result)
      setActiveTab('execution')
      setSession((prev) =>
        prev ? { ...prev, status: result.status } : prev
      )
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Automated form filling failed.'
      setError(msg)
      setLastFailedAction('execute')
    } finally {
      setExecuting(false)
    }
  }

  const handleCancel = async () => {
    if (!session) return
    setCancelling(true)
    setError(null)
    setLastFailedAction(null)
    try {
      const cancelled = await cancelAutofillSession(session.id)
      setSession(cancelled)
      setPreview(null)
      setExecution(null)
      setReviewQuestions(undefined)
      setReviewSummary(null)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to cancel autofill session.'
      setError(msg)
    } finally {
      setCancelling(false)
    }
  }

  const handleReviewUpdated = (review: ReviewSummaryResponse) => {
    setReviewQuestions(review.questions)
    setReviewSummary(review.summary)
    setSession((prev) =>
      prev
        ? {
            ...prev,
            status: review.status,
            reviewed_at: review.reviewed_at,
            review_summary: review.summary,
            questions: review.questions,
          }
        : prev
    )
  }

  const isTerminalSubmission =
    session?.status === 'submitted_verified' ||
    session?.status === 'submission_uncertain'

  const filledAndVerifiedFields =
    execution?.field_results.filter(
      (r) => r.status === 'verified' || r.status === 'filled'
    ) || []
  const skippedFields =
    execution?.field_results.filter((r) => r.status.startsWith('skipped_')) ||
    []
  const failedFields =
    execution?.field_results.filter((r) => r.status === 'failed') || []

  return (
    <Card
      className="border-primary/20 shadow-sm"
      data-testid="autofill-preparation-panel"
    >
      <CardHeader className="pb-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
          <div>
            <CardTitle className="text-base font-bold flex items-center gap-2">
              <Bot className="h-4 w-4 text-primary" aria-hidden="true" />
              External Application Autofill Assistant
            </CardTitle>
            <CardDescription className="text-xs mt-1">
              Inspect supported Greenhouse or Lever application forms, populate verified candidate fields, and attach your resume without automatic submission.
            </CardDescription>
          </div>
          {session && (
            <div className="flex items-center gap-2 shrink-0">
              <Badge variant="outline" className="capitalize text-xs">
                {session.ats_provider}
              </Badge>
              <Badge
                variant={
                  session.status === 'cancelled'
                    ? 'destructive'
                    : session.status === 'fields_populated' ||
                      session.status === 'candidate_review'
                    ? 'default'
                    : 'secondary'
                }
                className="text-xs"
                data-testid="autofill-session-status"
              >
                {session.status}
              </Badge>
            </div>
          )}
        </div>
      </CardHeader>

      <CardContent className="space-y-4">
        {!isAuthenticated ? (
          <div className="rounded-lg border border-dashed border-border p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3 bg-muted/20">
            <p className="text-xs text-muted-foreground">
              Sign in to prepare an autofill session, inspect external ATS application fields, and populate supported inputs.
            </p>
            <Link to="/login">
              <Button size="sm" variant="outline">
                <LogIn className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                Sign In
              </Button>
            </Link>
          </div>
        ) : (
          <>
            {/* Safety boundary notice */}
            <div className="rounded-lg border border-blue-500/20 bg-blue-500/5 p-3 text-xs text-muted-foreground flex items-start gap-2">
              <ShieldCheck
                className="h-4 w-4 text-primary shrink-0 mt-0.5"
                aria-hidden="true"
              />
              <span>
                <strong>Non-Submission Guarantee:</strong> CareerLens populates only verified profile data and your stored resume. It never bypasses CAPTCHAs or submits external applications automatically.
              </span>
            </div>

            {error && (
              <div
                role="alert"
                data-testid="autofill-error-alert"
                className="flex items-start justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive"
              >
                <div className="flex items-start gap-2">
                  <AlertCircle
                    className="h-4 w-4 shrink-0 mt-0.5"
                    aria-hidden="true"
                  />
                  <span>{error}</span>
                </div>
                {session &&
                  session.status !== 'cancelled' &&
                  lastFailedAction && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        lastFailedAction === 'execute'
                          ? void handleExecuteAutofill(true)
                          : void handleInspect()
                      }
                      disabled={inspecting || executing}
                      className="h-7 text-xs shrink-0"
                    >
                      Retry
                    </Button>
                  )}
              </div>
            )}

            {/* Capabilities / Worker Availability Notice */}
            {capabilities &&
              capabilities.browser_automation_available &&
              capabilities.polling_worker_online && (
                <div
                  role="status"
                  data-testid="worker-online-notice"
                  className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-800 dark:text-emerald-300 flex items-start gap-2"
                >
                  <CheckCircle2
                    className="h-4 w-4 shrink-0 mt-0.5"
                    aria-hidden="true"
                  />
                  <span>
                    Local Browser Worker Connected ({capabilities.worker_mode || 'polling'}).{' '}
                    {capabilities.reason}
                  </span>
                </div>
              )}

            {capabilities && !capabilities.browser_automation_available && (
              <div
                role="status"
                data-testid="autofill-capabilities-notice"
                className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-300 flex items-start gap-2"
              >
                <AlertTriangle
                  className="h-4 w-4 shrink-0 mt-0.5"
                  aria-hidden="true"
                />
                <span>{capabilities.reason}</span>
              </div>
            )}

            {/* Single Active Application Lock Banner (Phase 36) */}
            {capabilities?.active_session &&
              capabilities.active_session.opportunity_id !== opportunityId && (
                <div
                  role="alert"
                  data-testid="active-application-lock-banner"
                  className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-900 dark:text-amber-200 flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                >
                  <span>
                    <strong>One Active Application at a Time:</strong> You currently have an open application for{' '}
                    <span className="font-semibold">
                      {capabilities.active_session.opportunity_title || 'another opportunity'}
                    </span>
                    . Finish or cancel it before starting another.
                  </span>
                  <div className="flex items-center gap-2 shrink-0">
                    <Link
                      to={`/opportunities/${capabilities.active_session.opportunity_id}`}
                      className="underline font-semibold"
                    >
                      Open Active Role
                    </Link>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={cancellingActiveLock}
                      onClick={() => void handleCancelConflictingActive()}
                      className="h-7 text-xs"
                    >
                      {cancellingActiveLock ? 'Cancelling...' : 'Cancel Active Session'}
                    </Button>
                  </div>
                </div>
              )}

            {/* Action Bar */}
            {(!session || session.status === 'cancelled') && (
              <div className="flex flex-wrap items-center gap-3">
                {capabilities?.browser_automation_available && (
                  <Button
                    type="button"
                    size="sm"
                    onClick={() => void handleApplySingleOpportunity()}
                    disabled={singleApplying}
                    data-testid="apply-single-opportunity-btn"
                  >
                    {singleApplying ? (
                      <>
                        <Loader2
                          className="mr-2 h-4 w-4 animate-spin"
                          aria-hidden="true"
                        />
                        Opening Employer Portal...
                      </>
                    ) : (
                      <>
                        <Sparkles className="mr-2 h-4 w-4" aria-hidden="true" />
                        Apply with Automated Assistant
                      </>
                    )}
                  </Button>
                )}
                <Button
                  type="button"
                  size="sm"
                  variant={
                    capabilities && !capabilities.browser_automation_available
                      ? 'default'
                      : 'secondary'
                  }
                  onClick={() => void handlePreparePacket()}
                  disabled={preparingPacket}
                  data-testid="prepare-application-packet-btn"
                >
                  {preparingPacket ? (
                    <>
                      <Loader2
                        className="mr-2 h-4 w-4 animate-spin"
                        aria-hidden="true"
                      />
                      Preparing Application...
                    </>
                  ) : (
                    <>
                      <FileCheck2
                        className="mr-2 h-4 w-4"
                        aria-hidden="true"
                      />
                      {packet
                        ? 'Refresh Prepared Application'
                        : 'Prepare Application Packet'}
                    </>
                  )}
                </Button>

                {(capabilities === null ||
                  capabilities.browser_automation_available) && (
                  <Button
                    type="button"
                    size="sm"
                    onClick={() => void handlePrepare()}
                    disabled={preparing}
                    data-testid="prepare-autofill-btn"
                  >
                    {preparing ? (
                      <>
                        <Loader2
                          className="mr-2 h-4 w-4 animate-spin"
                          aria-hidden="true"
                        />
                        Preparing Session...
                      </>
                    ) : (
                      <>
                        <ClipboardList
                          className="mr-2 h-4 w-4"
                          aria-hidden="true"
                        />
                        {session?.status === 'cancelled'
                          ? 'Prepare New Session'
                          : 'Prepare Autofill Session'}
                      </>
                    )}
                  </Button>
                )}

                {resumableSession && !packet && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      if (capabilities?.browser_automation_available) {
                        handleResumeSession()
                      } else {
                        void handlePreparePacket()
                      }
                    }}
                    data-testid="resume-unfinished-btn"
                  >
                    Resume Unfinished Preparation
                  </Button>
                )}
              </div>
            )}

            {/* Unified Phase 36 Single-Opportunity Portal Automation Card */}
            {singleAppState && (!session || session.status === 'cancelled') && (
              <div
                data-testid="single-application-workflow-card"
                className="rounded-lg border border-primary/30 bg-primary/5 p-4 space-y-4 text-xs"
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-border/60 pb-3">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-bold text-sm text-foreground">
                        {singleAppState.opportunity_title} — {singleAppState.opportunity_company}
                      </span>
                      <Badge variant="outline" className="capitalize text-[10px]">
                        Stage: {singleAppState.workflow_stage.replace(/_/g, ' ')}
                      </Badge>
                      {singleAppState.linked_application_status && (
                        <Badge variant="secondary" className="capitalize text-[10px]">
                          Tracking: {singleAppState.linked_application_status}
                        </Badge>
                      )}
                    </div>
                    <p className="text-muted-foreground mt-1">{singleAppState.guidance_message}</p>
                    {(singleAppState.worker_job_status === 'queued' ||
                      singleAppState.worker_job_status === 'claimed' ||
                      singleAppState.worker_job_status === 'running') && (
                      <div
                        role="status"
                        data-testid="worker-job-progress-banner"
                        className="mt-2 inline-flex items-center gap-2 rounded border border-primary/30 bg-background px-2.5 py-1 text-[11px] font-medium text-primary"
                      >
                        <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        <span>
                          Worker job status: {singleAppState.worker_job_status} (waiting for local browser worker)
                        </span>
                      </div>
                    )}
                  </div>
                  <a
                    href={singleAppState.target_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center justify-center rounded-md border border-input bg-background px-3 py-1.5 text-xs font-semibold text-foreground hover:bg-muted shrink-0"
                  >
                    Open Employer Portal
                  </a>
                </div>

                {singleAppState.execution_summary && (
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                    <div className="rounded border border-border bg-background p-2">
                      <span className="text-muted-foreground block">Detected</span>
                      <span className="font-bold text-sm">
                        {singleAppState.execution_summary.total_detected_fields}
                      </span>
                    </div>
                    <div className="rounded border border-border bg-background p-2">
                      <span className="text-muted-foreground block">Filled</span>
                      <span className="font-bold text-sm text-emerald-600">
                        {singleAppState.execution_summary.filled_count}
                      </span>
                    </div>
                    <div className="rounded border border-border bg-background p-2">
                      <span className="text-muted-foreground block">Resume</span>
                      <span className="font-bold text-sm capitalize">
                        {singleAppState.resume_attachment?.status.replace(/_/g, ' ') || 'N/A'}
                      </span>
                    </div>
                    <div className="rounded border border-border bg-background p-2">
                      <span className="text-muted-foreground block">Failed</span>
                      <span className="font-bold text-sm text-destructive">
                        {singleAppState.execution_summary.failed_count}
                      </span>
                    </div>
                  </div>
                )}

                {singleAppState.workflow_stage !== 'submitted_verified' &&
                  singleAppState.workflow_stage !== 'cancelled' && (
                    <form
                      onSubmit={(e) => void handleApplySingleAnswers(e)}
                      className="space-y-3 border-t border-border/60 pt-3"
                    >
                      {singleAppState.questions
                        .filter((q) => !q.answer || q.required)
                        .map((q) => (
                          <div key={q.field_key} className="space-y-1">
                            <label
                              htmlFor={`single-q-${q.field_key}`}
                              className="block font-medium text-foreground"
                            >
                              {q.question_text} {q.required ? '*' : ''}
                            </label>
                            <input
                              id={`single-q-${q.field_key}`}
                              type="text"
                              value={singleAnswers[q.field_key] || ''}
                              onChange={(e) =>
                                setSingleAnswers((prev) => ({
                                  ...prev,
                                  [q.field_key]: e.target.value,
                                }))
                              }
                              placeholder={`Enter ${q.question_text}`}
                              className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                            />
                          </div>
                        ))}

                      <div className="space-y-1">
                        <label
                          htmlFor="single-cover-letter"
                          className="block font-medium text-foreground"
                        >
                          Cover Letter (Optional Candidate Input)
                        </label>
                        <textarea
                          id="single-cover-letter"
                          rows={2}
                          value={singleAnswers.cover_letter || ''}
                          onChange={(e) =>
                            setSingleAnswers((prev) => ({
                              ...prev,
                              cover_letter: e.target.value,
                            }))
                          }
                          placeholder="Optional tailored cover letter to populate into portal..."
                          className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                        />
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          type="submit"
                          size="sm"
                          variant="outline"
                          disabled={savingSingleAnswers}
                          data-testid="apply-single-answers-btn"
                        >
                          {savingSingleAnswers
                            ? 'Populating Answers...'
                            : 'Fill Answers on Portal'}
                        </Button>

                        <Button
                          type="button"
                          size="sm"
                          disabled={verifyingPortal}
                          onClick={() => void handleVerifyPortalSubmission()}
                          data-testid="verify-portal-submission-btn"
                        >
                          {verifyingPortal ? (
                            <>
                              <Loader2
                                className="mr-1.5 h-3.5 w-3.5 animate-spin"
                                aria-hidden="true"
                              />
                              Checking Portal Confirmation...
                            </>
                          ) : (
                            'Verify Employer Confirmation'
                          )}
                        </Button>
                      </div>
                    </form>
                  )}

                {singleAppState.verification_evidence.length > 0 && (
                  <div
                    role="status"
                    data-testid="single-verification-evidence"
                    className="rounded border border-emerald-500/30 bg-emerald-500/10 p-3 text-emerald-800 dark:text-emerald-300 space-y-1"
                  >
                    <p className="font-semibold">
                      Verified Submission Evidence
                      {singleAppState.confirmation_reference
                        ? ` (Ref: ${singleAppState.confirmation_reference})`
                        : ''}
                    </p>
                    <ul className="list-disc pl-4">
                      {singleAppState.verification_evidence.map((ev, idx) => (
                        <li key={idx}>{ev}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {/* Guided Browser-Free Application Preparation Packet */}
            {packet && (!session || session.status === 'cancelled') && (
              <div
                data-testid="application-packet-card"
                className="rounded-lg border border-border bg-muted/20 p-4 space-y-4 text-xs"
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 border-b border-border/60 pb-3">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-bold text-sm text-foreground">
                        Prepared Application Draft
                      </span>
                      <Badge variant="outline" className="text-[10px]">
                        Draft Saved — Not Submitted
                      </Badge>
                      {packet.linked_application_status && (
                        <Badge variant="secondary" className="capitalize text-[10px]">
                          Tracking: {packet.linked_application_status}
                        </Badge>
                      )}
                    </div>
                    <p className="text-muted-foreground mt-1">
                      {packet.guidance_message}
                    </p>
                  </div>
                  {packet.target_url && (
                    <a
                      href={packet.target_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center justify-center rounded-md bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground hover:bg-primary/90 shrink-0"
                    >
                      Continue Manually on Employer Site
                    </a>
                  )}
                </div>

                {/* Verified Candidate Fields Summary */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {[
                    [
                      'Full Name',
                      (packet.normalized_payload?.contact as Record<string, unknown> | undefined)
                        ?.full_name,
                    ],
                    [
                      'Email',
                      (packet.normalized_payload?.contact as Record<string, unknown> | undefined)
                        ?.email,
                    ],
                    [
                      'Phone',
                      (packet.normalized_payload?.contact as Record<string, unknown> | undefined)
                        ?.phone,
                    ],
                    [
                      'Location',
                      (packet.normalized_payload?.contact as Record<string, unknown> | undefined)
                        ?.location_full,
                    ],
                    ['Resume', packet.resume_filename],
                  ].map(([label, val]) => (
                    <div
                      key={String(label)}
                      className="rounded border border-border/60 bg-background p-2 flex justify-between gap-2"
                    >
                      <span className="text-muted-foreground">{String(label)}</span>
                      <span className="font-medium text-foreground truncate">
                        {val ? String(val) : 'Missing'}
                      </span>
                    </div>
                  ))}
                </div>

                {/* Missing Mandatory Information & Editable Notes */}
                <form
                  onSubmit={(e) => void handleSavePreparationAnswers(e)}
                  className="space-y-3 border-t border-border/60 pt-3"
                >
                  {packet.missing_mandatory_fields.length > 0 && (
                    <div
                      data-testid="packet-missing-fields"
                      className="rounded border border-amber-500/30 bg-amber-500/10 p-3 space-y-2"
                    >
                      <p className="font-semibold text-amber-800 dark:text-amber-300">
                        Missing Mandatory Information ({packet.missing_mandatory_fields.length})
                      </p>
                      {packet.missing_mandatory_fields.map((gap) => (
                        <div key={gap.field_key} className="space-y-1">
                          <label
                            htmlFor={`prep-${gap.field_key}`}
                            className="block font-medium text-foreground"
                          >
                            {gap.label}
                          </label>
                          <p className="text-[11px] text-muted-foreground">
                            {gap.hint}
                          </p>
                          {gap.field_key !== 'resume' && (
                            <input
                              id={`prep-${gap.field_key}`}
                              type="text"
                              value={prepAnswers[gap.field_key] || ''}
                              onChange={(e) =>
                                setPrepAnswers((prev) => ({
                                  ...prev,
                                  [gap.field_key]: e.target.value,
                                }))
                              }
                              placeholder={`Enter ${gap.label}`}
                              className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                            />
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="space-y-1">
                    <label
                      htmlFor="prep-work-auth"
                      className="block font-medium text-foreground"
                    >
                      Work Authorization / Availability Answer (Optional Draft)
                    </label>
                    <input
                      id="prep-work-auth"
                      type="text"
                      value={prepAnswers['custom.work_authorization'] || ''}
                      onChange={(e) =>
                        setPrepAnswers((prev) => ({
                          ...prev,
                          'custom.work_authorization': e.target.value,
                        }))
                      }
                      placeholder="e.g. Authorized to work; 2 weeks notice"
                      className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                    />
                  </div>

                  <div className="space-y-1">
                    <label
                      htmlFor="prep-notes"
                      className="block font-medium text-foreground"
                    >
                      Preparation Notes
                    </label>
                    <textarea
                      id="prep-notes"
                      rows={2}
                      value={prepNotes}
                      onChange={(e) => setPrepNotes(e.target.value)}
                      placeholder="Notes or links to include when applying manually..."
                      className="w-full rounded border border-input bg-background px-2.5 py-1.5 text-xs"
                    />
                  </div>

                  {packetSavedMsg && (
                    <p
                      role="status"
                      data-testid="packet-saved-status"
                      className="text-emerald-700 dark:text-emerald-400 font-medium"
                    >
                      {packetSavedMsg}
                    </p>
                  )}

                  <div className="flex items-center gap-2">
                    <Button
                      type="submit"
                      size="sm"
                      disabled={packetSaving}
                      data-testid="save-prep-answers-btn"
                    >
                      {packetSaving ? 'Saving Draft...' : 'Save Prepared Answers'}
                    </Button>
                  </div>
                </form>
              </div>
            )}

            {session && session.status !== 'cancelled' && (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant={preview ? 'outline' : 'default'}
                  onClick={() => void handleInspect()}
                  disabled={
                    inspecting || executing || cancelling || isTerminalSubmission
                  }
                  data-testid="inspect-autofill-btn"
                >
                  {inspecting ? (
                    <>
                      <Loader2
                        className="mr-2 h-4 w-4 animate-spin"
                        aria-hidden="true"
                      />
                      Inspecting Application Form...
                    </>
                  ) : (
                    <>
                      <Play className="mr-2 h-3.5 w-3.5" aria-hidden="true" />
                      {preview ? 'Re-inspect Form' : 'Inspect Application Form'}
                    </>
                  )}
                </Button>

                {preview && preview.detected_fields.length > 0 && (
                  <Button
                    type="button"
                    size="sm"
                    onClick={() =>
                      void handleExecuteAutofill(Boolean(execution))
                    }
                    disabled={
                      inspecting ||
                      executing ||
                      cancelling ||
                      isTerminalSubmission
                    }
                    data-testid="start-autofill-btn"
                  >
                    {executing ? (
                      <>
                        <Loader2
                          className="mr-2 h-4 w-4 animate-spin"
                          aria-hidden="true"
                        />
                        Populating Form Fields...
                      </>
                    ) : (
                      <>
                        <Sparkles
                          className="mr-2 h-3.5 w-3.5"
                          aria-hidden="true"
                        />
                        {execution ? 'Re-run Autofill' : 'Start Autofill'}
                      </>
                    )}
                  </Button>
                )}

                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void handleCancel()}
                  disabled={inspecting || cancelling || isTerminalSubmission}
                  data-testid="cancel-autofill-btn"
                >
                  <XCircle className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                  {cancelling ? 'Cancelling...' : 'Cancel Session'}
                </Button>
              </div>
            )}

            {/* Execution Progress Banner */}
            {executing && (
              <div
                role="status"
                data-testid="autofill-execution-progress"
                className="rounded-lg border border-primary/20 bg-primary/5 p-3 text-xs flex items-center gap-2 text-foreground"
              >
                <Loader2
                  className="h-4 w-4 animate-spin text-primary shrink-0"
                  aria-hidden="true"
                />
                <span>
                  Populating verified fields and attaching your authorized resume without submitting...
                </span>
              </div>
            )}

            {/* Execution Summary & Results (Phase 27.4) */}
            {execution && (
              <div
                className="space-y-4 pt-3 border-t border-border/60"
                data-testid="autofill-execution-section"
              >
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs flex items-start gap-2 text-emerald-800 dark:text-emerald-300">
                  <CheckCircle2
                    className="h-4 w-4 shrink-0 mt-0.5"
                    aria-hidden="true"
                  />
                  <div>
                    <p className="font-semibold">{execution.notice}</p>
                    <p className="text-[11px] opacity-90 mt-0.5">
                      Populated {execution.summary.filled_count} of{' '}
                      {execution.summary.total_detected_fields} detected fields (
                      {execution.summary.verified_count} verified,{' '}
                      {execution.summary.skipped_count} skipped,{' '}
                      {execution.summary.failed_count} failed).
                    </p>
                  </div>
                </div>

                {/* Aggregate Counts */}
                <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Total Fields
                    </span>
                    <span className="text-lg font-bold text-foreground">
                      {execution.summary.total_detected_fields}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Filled
                    </span>
                    <span className="text-lg font-bold text-primary">
                      {execution.summary.filled_count}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Verified
                    </span>
                    <span className="text-lg font-bold text-emerald-600 dark:text-emerald-400">
                      {execution.summary.verified_count}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Skipped
                    </span>
                    <span className="text-lg font-bold text-amber-600 dark:text-amber-400">
                      {execution.summary.skipped_count}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Failed
                    </span>
                    <span className="text-lg font-bold text-rose-600 dark:text-rose-400">
                      {execution.summary.failed_count}
                    </span>
                  </div>
                </div>

                {/* Resume Attachment Status */}
                <div
                  className="rounded-lg border border-border bg-muted/30 p-3 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                  data-testid="autofill-resume-status"
                >
                  <div className="flex items-center gap-2">
                    <FileCheck2
                      className="h-4 w-4 text-primary shrink-0"
                      aria-hidden="true"
                    />
                    <div>
                      <span className="font-semibold text-foreground">
                        Resume Attachment:{' '}
                      </span>
                      <span className="text-muted-foreground">
                        {execution.resume_attachment.filename
                          ? `${execution.resume_attachment.filename} (${(execution.resume_attachment.file_type || '').toUpperCase()})`
                          : execution.resume_attachment.reason ||
                            'No resume file attached'}
                      </span>
                    </div>
                  </div>
                  <Badge
                    variant={
                      execution.resume_attachment.status === 'attached_verified'
                        ? 'default'
                        : execution.resume_attachment.status === 'failed'
                        ? 'destructive'
                        : 'secondary'
                    }
                    className="text-[10px] w-fit"
                  >
                    {execution.resume_attachment.status}
                  </Badge>
                </div>
              </div>
            )}

            {/* Preview & Inspection Results */}
            {preview && (
              <div
                className="space-y-4 pt-2 border-t border-border/60"
                data-testid="autofill-preview-section"
              >
                {/* Summary Grid */}
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Detected Fields
                    </span>
                    <span className="text-lg font-bold text-foreground">
                      {preview.summary.total_detected_fields}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Mapped Fields
                    </span>
                    <span className="text-lg font-bold text-emerald-600 dark:text-emerald-400">
                      {preview.summary.mapped_count}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Uncertain (Review)
                    </span>
                    <span className="text-lg font-bold text-amber-600 dark:text-amber-400">
                      {preview.summary.uncertain_count}
                    </span>
                  </div>
                  <div className="rounded-lg border border-border bg-card p-3">
                    <span className="text-[11px] text-muted-foreground block">
                      Missing Required
                    </span>
                    <span className="text-lg font-bold text-rose-600 dark:text-rose-400">
                      {preview.summary.missing_required_count}
                    </span>
                  </div>
                </div>

                {/* Empty detection state */}
                {preview.detected_fields.length === 0 && (
                  <div className="rounded-lg border border-dashed border-border p-5 text-center text-xs text-muted-foreground">
                    {preview.notes[0] ||
                      'No supported application form fields were detected on this page.'}
                  </div>
                )}

                {/* Missing Required Fields Callout */}
                {preview.missing_required_fields.length > 0 && (
                  <div
                    className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-3 space-y-2"
                    data-testid="autofill-missing-required"
                  >
                    <p className="text-xs font-semibold text-rose-700 dark:text-rose-400 flex items-center gap-1.5">
                      <AlertCircle className="h-4 w-4" aria-hidden="true" />
                      Missing Required Fields (
                      {preview.missing_required_fields.length})
                    </p>
                    <ul className="space-y-1 text-xs text-muted-foreground">
                      {preview.missing_required_fields.map((item) => (
                        <li key={item.field_key}>
                          <span className="font-medium text-foreground">
                            {item.label}
                          </span>{' '}
                          ({item.field_type}) — {item.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Uncertain Mappings Callout */}
                {preview.uncertain_mappings.length > 0 && (
                  <div
                    className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 space-y-2"
                    data-testid="autofill-uncertain-mappings"
                  >
                    <p className="text-xs font-semibold text-amber-700 dark:text-amber-300 flex items-center gap-1.5">
                      <AlertTriangle className="h-4 w-4" aria-hidden="true" />
                      Uncertain Mappings Requiring Review (
                      {preview.uncertain_mappings.length})
                    </p>
                    <ul className="space-y-1 text-xs text-muted-foreground">
                      {preview.uncertain_mappings.map((item) => (
                        <li key={item.field_key}>
                          <span className="font-medium text-foreground">
                            {item.label}
                          </span>
                          : {formatMappedValue(item.mapped_value)} —{' '}
                          {item.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Tabs: Execution Results / Mappings Preview / Detected Form Fields */}
                {preview.detected_fields.length > 0 && (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center gap-2 border-b border-border/60 pb-2">
                      {execution && (
                        <Button
                          type="button"
                          size="sm"
                          variant={
                            activeTab === 'execution' ? 'default' : 'ghost'
                          }
                          onClick={() => setActiveTab('execution')}
                          className="h-7 text-xs"
                          data-testid="tab-execution-results"
                        >
                          Execution Results ({execution.field_results.length})
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant={
                          activeTab === 'mappings' ? 'default' : 'ghost'
                        }
                        onClick={() => setActiveTab('mappings')}
                        className="h-7 text-xs"
                      >
                        Candidate Mappings ({preview.field_mappings.length})
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant={activeTab === 'fields' ? 'default' : 'ghost'}
                        onClick={() => setActiveTab('fields')}
                        className="h-7 text-xs"
                      >
                        Detected Form Fields ({preview.detected_fields.length})
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant={
                          activeTab === 'questions' ? 'default' : 'ghost'
                        }
                        onClick={() => setActiveTab('questions')}
                        className="h-7 text-xs"
                        data-testid="tab-questions-review"
                      >
                        Questions & Review
                        {reviewSummary
                          ? ` (${reviewSummary.answered_count}/${reviewSummary.total_questions})`
                          : ''}
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant={
                          activeTab === 'final_submit' ? 'default' : 'ghost'
                        }
                        onClick={() => setActiveTab('final_submit')}
                        className="h-7 text-xs"
                        data-testid="tab-final-submit"
                      >
                        Final Review & Submit
                      </Button>
                    </div>

                    {activeTab === 'execution' && execution && (
                      <div
                        className="space-y-4"
                        data-testid="execution-results-list"
                      >
                        {filledAndVerifiedFields.length > 0 && (
                          <div className="space-y-2">
                            <p className="text-xs font-semibold text-emerald-700 dark:text-emerald-400">
                              Populated Fields ({filledAndVerifiedFields.length}
                              )
                            </p>
                            {filledAndVerifiedFields.map((r) => (
                              <div
                                key={r.field_key}
                                className="rounded-lg border border-border p-2.5 text-xs flex items-center justify-between gap-2"
                              >
                                <div className="min-w-0">
                                  <span className="font-semibold text-foreground">
                                    {r.label}
                                  </span>
                                  <span className="ml-2 text-[11px] text-muted-foreground">
                                    [{r.field_type}]
                                  </span>
                                  {r.mapping_source && (
                                    <span className="ml-2 text-[11px] text-muted-foreground">
                                      ({r.mapping_source})
                                    </span>
                                  )}
                                </div>
                                <Badge variant="default" className="text-[10px]">
                                  {formatExecutionStatusLabel(r.status)}
                                </Badge>
                              </div>
                            ))}
                          </div>
                        )}

                        {skippedFields.length > 0 && (
                          <div className="space-y-2">
                            <p className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                              Skipped Fields ({skippedFields.length})
                            </p>
                            {skippedFields.map((r) => (
                              <div
                                key={r.field_key}
                                className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-2.5 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                              >
                                <div className="min-w-0">
                                  <span className="font-semibold text-foreground">
                                    {r.label}
                                  </span>
                                  {r.reason && (
                                    <p className="text-[11px] text-muted-foreground mt-0.5">
                                      {r.reason}
                                    </p>
                                  )}
                                </div>
                                <Badge
                                  variant="secondary"
                                  className="text-[10px] shrink-0 w-fit"
                                >
                                  {formatExecutionStatusLabel(r.status)}
                                </Badge>
                              </div>
                            ))}
                          </div>
                        )}

                        {failedFields.length > 0 && (
                          <div className="space-y-2">
                            <p className="text-xs font-semibold text-rose-700 dark:text-rose-400">
                              Failed Fields ({failedFields.length})
                            </p>
                            {failedFields.map((r) => (
                              <div
                                key={r.field_key}
                                className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-2.5 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                              >
                                <div className="min-w-0">
                                  <span className="font-semibold text-foreground">
                                    {r.label}
                                  </span>
                                  {r.reason && (
                                    <p className="text-[11px] text-muted-foreground mt-0.5">
                                      {r.reason}
                                    </p>
                                  )}
                                </div>
                                <Badge
                                  variant="destructive"
                                  className="text-[10px] shrink-0 w-fit"
                                >
                                  {formatExecutionStatusLabel(r.status)}
                                </Badge>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    {activeTab === 'mappings' && (
                      <div className="space-y-2">
                        {preview.field_mappings.map((m) => (
                          <div
                            key={m.field_key}
                            className="rounded-lg border border-border p-3 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2"
                          >
                            <div className="space-y-0.5 min-w-0">
                              <div className="flex items-center gap-2 flex-wrap">
                                <span className="font-semibold text-foreground">
                                  {m.label}
                                </span>
                                {m.required && (
                                  <Badge
                                    variant="outline"
                                    className="text-[10px]"
                                  >
                                    Required
                                  </Badge>
                                )}
                                <span className="text-[11px] text-muted-foreground">
                                  [{m.field_type}]
                                </span>
                              </div>
                              <p className="text-muted-foreground truncate">
                                Value:{' '}
                                <span className="text-foreground font-medium">
                                  {formatMappedValue(m.mapped_value)}
                                </span>
                                {m.candidate_source && (
                                  <span className="ml-2 text-[11px]">
                                    (from {m.candidate_source})
                                  </span>
                                )}
                              </p>
                            </div>
                            <div className="flex items-center gap-1.5 shrink-0">
                              <Badge
                                variant={
                                  m.mapping_status === 'mapped'
                                    ? 'default'
                                    : m.mapping_status === 'uncertain'
                                    ? 'secondary'
                                    : 'outline'
                                }
                                className="capitalize text-[10px]"
                              >
                                {m.mapping_status === 'mapped' && (
                                  <CheckCircle2
                                    className="mr-1 h-3 w-3"
                                    aria-hidden="true"
                                  />
                                )}
                                {m.mapping_status}
                              </Badge>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {activeTab === 'fields' && (
                      <div className="space-y-2">
                        {preview.detected_fields.map((f) => (
                          <div
                            key={f.field_key}
                            className="rounded-lg border border-border p-3 text-xs space-y-1"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-semibold text-foreground">
                                {f.label}
                              </span>
                              <div className="flex items-center gap-1.5">
                                <Badge
                                  variant="secondary"
                                  className="text-[10px]"
                                >
                                  {f.field_type}
                                </Badge>
                                {f.required && (
                                  <Badge
                                    variant="outline"
                                    className="text-[10px]"
                                  >
                                    Required
                                  </Badge>
                                )}
                              </div>
                            </div>
                            {f.placeholder && (
                              <p className="text-muted-foreground">
                                Placeholder: {f.placeholder}
                              </p>
                            )}
                            {f.options.length > 0 && (
                              <p className="text-muted-foreground">
                                Options:{' '}
                                {f.options.map((o) => o.label).join(', ')}
                              </p>
                            )}
                            {f.locator_strategy && (
                              <p className="text-[11px] text-muted-foreground">
                                Locator: {f.locator_strategy.strategy} (
                                {f.locator_strategy.value})
                              </p>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {activeTab === 'questions' && session && (
                      <AutofillReviewSection
                        sessionId={session.id}
                        sessionStatus={session.status}
                        initialQuestions={reviewQuestions}
                        initialSummary={reviewSummary}
                        onReviewUpdated={handleReviewUpdated}
                      />
                    )}

                    {activeTab === 'final_submit' && session && (
                      <AutofillFinalSubmissionSection
                        sessionId={session.id}
                        sessionStatus={session.status}
                        onNavigateTab={(tab) => setActiveTab(tab)}
                        onSessionStatusChanged={(
                          nextStatus,
                          subRes?: SubmissionResultResponse | null
                        ) => {
                          setSession((prev) =>
                            prev
                              ? {
                                  ...prev,
                                  status: nextStatus,
                                  verification_status:
                                    subRes?.verification_status ??
                                    prev.verification_status,
                                  confirmation_reference:
                                    subRes?.confirmation_reference ??
                                    prev.confirmation_reference,
                                  submitted_at:
                                    subRes?.submitted_at ?? prev.submitted_at,
                                  linked_application_id:
                                    subRes?.application_id ??
                                    prev.linked_application_id,
                                }
                              : prev
                          )
                          if (nextStatus === 'submitted_verified') {
                            onApplicationUpdated?.()
                          }
                        }}
                      />
                    )}
                  </div>
                )}
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
