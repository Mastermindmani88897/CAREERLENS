/**
 * AutofillPreparationPanel for Phase 27.3.
 * Enables authenticated candidates to prepare an ATS autofill session,
 * launch Playwright form inspection, review detected fields, mapped candidate values,
 * uncertain mappings, missing required fields, and cancel the session.
 * Never submits external applications automatically.
 */

import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertCircle,
  AlertTriangle,
  Bot,
  CheckCircle2,
  ClipboardList,
  Loader2,
  LogIn,
  Play,
  ShieldCheck,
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
import {
  AutofillError,
  cancelAutofillSession,
  inspectAutofillSession,
  prepareAutofillSession,
} from '@/services/autofillService'
import type {
  AutofillPreviewResponse,
  AutofillSessionResponse,
} from '@/types/autofill'

interface AutofillPreparationPanelProps {
  opportunityId: string
  jobUrl: string | null
  isAuthenticated: boolean
}

function formatMappedValue(val: unknown): string {
  if (val === null || val === undefined || val === '') return '—'
  if (typeof val === 'string') return val
  if (typeof val === 'object' && val !== null && 'filename' in val) {
    return String((val as { filename?: unknown }).filename || 'Attached Resume')
  }
  return JSON.stringify(val)
}

export function AutofillPreparationPanel({
  opportunityId,
  jobUrl,
  isAuthenticated,
}: AutofillPreparationPanelProps) {
  const [session, setSession] = React.useState<AutofillSessionResponse | null>(
    null
  )
  const [preview, setPreview] = React.useState<AutofillPreviewResponse | null>(
    null
  )
  const [activeTab, setActiveTab] = React.useState<'mappings' | 'fields'>(
    'mappings'
  )
  const [preparing, setPreparing] = React.useState(false)
  const [inspecting, setInspecting] = React.useState(false)
  const [cancelling, setCancelling] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)

  if (!jobUrl) {
    return null
  }

  const handlePrepare = async () => {
    setPreparing(true)
    setError(null)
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
    try {
      const result = await inspectAutofillSession(session.id)
      setPreview(result)
      setSession((prev) =>
        prev ? { ...prev, status: result.status } : prev
      )
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'External form inspection failed.'
      setError(msg)
    } finally {
      setInspecting(false)
    }
  }

  const handleCancel = async () => {
    if (!session) return
    setCancelling(true)
    setError(null)
    try {
      const cancelled = await cancelAutofillSession(session.id)
      setSession(cancelled)
      setPreview(null)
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
              External Application Autofill Preview
            </CardTitle>
            <CardDescription className="text-xs mt-1">
              Inspect supported Greenhouse or Lever application forms and preview candidate field mappings without automatic submission.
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
                    : session.status === 'candidate_review'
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
              Sign in to prepare an autofill session and inspect external ATS application fields.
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
                <strong>Review-Only Mode:</strong> Inspection detects fields and maps your verified profile data locally. CareerLens never bypasses CAPTCHAs or submits external applications automatically.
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
                {session && session.status !== 'cancelled' && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => void handleInspect()}
                    disabled={inspecting}
                    className="h-7 text-xs shrink-0"
                  >
                    Retry
                  </Button>
                )}
              </div>
            )}

            {/* Action Bar */}
            {(!session || session.status === 'cancelled') && (
              <div className="flex flex-wrap items-center gap-3">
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
              </div>
            )}

            {session && session.status !== 'cancelled' && (
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  size="sm"
                  onClick={() => void handleInspect()}
                  disabled={inspecting || cancelling}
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

                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => void handleCancel()}
                  disabled={inspecting || cancelling}
                  data-testid="cancel-autofill-btn"
                >
                  <XCircle className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                  {cancelling ? 'Cancelling...' : 'Cancel Session'}
                </Button>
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

                {/* Tabs: Mappings Preview vs Detected Form Fields */}
                {preview.detected_fields.length > 0 && (
                  <div className="space-y-3">
                    <div className="flex items-center gap-2 border-b border-border/60 pb-2">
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
                    </div>

                    {activeTab === 'mappings' ? (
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
                    ) : (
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
