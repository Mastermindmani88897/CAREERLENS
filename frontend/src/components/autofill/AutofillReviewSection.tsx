/**
 * AutofillReviewSection for Phase 27.5 — Missing Answers Collection & Candidate Review.
 * Enables candidates to inspect unanswered & screening questions, view verified profile
 * suggestions (distinct from AI/candidate-entered answers), enter/edit/confirm answers,
 * check required question readiness, and save review drafts without submitting.
 */

import * as React from 'react'
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Loader2,
  RefreshCw,
  Save,
  ShieldCheck,
} from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  AutofillError,
  confirmApplicationAnswers,
  getApplicationQuestions,
  saveApplicationAnswers,
  updateSingleAnswer,
} from '@/services/autofillService'
import type {
  AnswerSubmissionItem,
  ApplicationQuestion,
  ReviewSummary,
  ReviewSummaryResponse,
} from '@/types/autofill'

interface AutofillReviewSectionProps {
  sessionId: string
  sessionStatus: string
  initialQuestions?: ApplicationQuestion[]
  initialSummary?: ReviewSummary | null
  onReviewUpdated?: (review: ReviewSummaryResponse) => void
}

interface QuestionDraftState {
  answer: unknown
  confirmed: boolean
  dirty: boolean
}

function formatCategoryLabel(category: string): string {
  return category.replaceAll('_', ' ')
}

function hasAnswerValue(answer: unknown): boolean {
  if (answer === null || answer === undefined) return false
  if (typeof answer === 'boolean') return true
  if (typeof answer === 'number') return !Number.isNaN(answer)
  if (Array.isArray(answer)) return answer.length > 0
  if (typeof answer === 'string') return answer.trim().length > 0
  return true
}

function buildInitialDrafts(
  questions: ApplicationQuestion[]
): Record<string, QuestionDraftState> {
  const next: Record<string, QuestionDraftState> = {}
  for (const q of questions) {
    next[q.field_key] = {
      answer: q.answer ?? null,
      confirmed: Boolean(q.confirmed),
      dirty: false,
    }
  }
  return next
}

function formatSuggestionDisplay(q: ApplicationQuestion): string {
  if (q.suggested_answer === null || q.suggested_answer === undefined) {
    return '—'
  }
  if (Array.isArray(q.suggested_answer)) {
    return q.suggested_answer.join(', ')
  }
  if (typeof q.suggested_answer === 'boolean') {
    return q.suggested_answer ? 'Yes' : 'No'
  }
  return String(q.suggested_answer)
}

export function AutofillReviewSection({
  sessionId,
  sessionStatus,
  initialQuestions,
  initialSummary,
  onReviewUpdated,
}: AutofillReviewSectionProps) {
  const [questions, setQuestions] = React.useState<ApplicationQuestion[]>(
    initialQuestions || []
  )
  const [summary, setSummary] = React.useState<ReviewSummary | null>(
    initialSummary ?? null
  )
  const [drafts, setDrafts] = React.useState<Record<string, QuestionDraftState>>(
    () => buildInitialDrafts(initialQuestions || [])
  )
  const [filterMode, setFilterMode] = React.useState<
    'all' | 'unanswered' | 'unconfirmed'
  >('all')
  const [loading, setLoading] = React.useState(false)
  const [saving, setSaving] = React.useState(false)
  const [confirming, setConfirming] = React.useState(false)
  const [savingKey, setSavingKey] = React.useState<string | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [validationErrors, setValidationErrors] = React.useState<
    Record<string, string>
  >({})
  const [successNotice, setSuccessNotice] = React.useState<string | null>(null)

  const isDisabledSession =
    sessionStatus === 'cancelled' || sessionStatus === 'submitted_verified'

  const loadQuestions = React.useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await getApplicationQuestions(sessionId)
      setQuestions(data.questions)
      setSummary(data.summary)
      setDrafts(buildInitialDrafts(data.questions))
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to load application questions.'
      setError(msg)
    } finally {
      setLoading(false)
    }
  }, [sessionId])

  const hasInitial = Boolean(initialQuestions && initialQuestions.length > 0)

  React.useEffect(() => {
    if (!hasInitial) {
      void loadQuestions()
    }
  }, [hasInitial, loadQuestions])

  const applyReviewResponse = (res: ReviewSummaryResponse) => {
    setQuestions(res.questions)
    setSummary(res.summary)
    setDrafts(buildInitialDrafts(res.questions))
    setValidationErrors({})
    setSuccessNotice(res.notice)
    onReviewUpdated?.(res)
  }

  const updateDraftValue = (
    fieldKey: string,
    answer: unknown,
    confirmed?: boolean
  ) => {
    setDrafts((prev) => {
      const current = prev[fieldKey] || {
        answer: null,
        confirmed: false,
        dirty: false,
      }
      return {
        ...prev,
        [fieldKey]: {
          answer,
          confirmed:
            confirmed !== undefined ? confirmed : hasAnswerValue(answer) ? current.confirmed : false,
          dirty: true,
        },
      }
    })
    setValidationErrors((prev) => {
      if (!prev[fieldKey]) return prev
      const copy = { ...prev }
      delete copy[fieldKey]
      return copy
    })
    setError(null)
  }

  const validateQuestionDraft = (
    q: ApplicationQuestion,
    draft: QuestionDraftState | undefined
  ): string | null => {
    const val = draft?.answer
    const present = hasAnswerValue(val)
    if (!present) {
      if (draft?.confirmed) {
        return 'Cannot confirm an empty answer.'
      }
      if (q.required) {
        return `Required question "${q.question_text}" must be answered.`
      }
      return null
    }
    if (q.question_type === 'numeric') {
      const parsed = Number(val)
      if (Number.isNaN(parsed) || parsed < 0) {
        return 'Please enter a valid non-negative number.'
      }
    }
    if (q.question_type === 'date' && typeof val === 'string') {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(val.trim())) {
        return 'Date must use YYYY-MM-DD format.'
      }
    }
    return null
  }

  const collectSavePayload = (): AnswerSubmissionItem[] | null => {
    const fieldErrs: Record<string, string> = {}
    const items: AnswerSubmissionItem[] = []

    for (const q of questions) {
      const draft = drafts[q.field_key]
      if (!draft) continue
      const present = hasAnswerValue(draft.answer)
      if (!present && !draft.dirty) continue

      const err = validateQuestionDraft(q, draft)
      if (err) {
        fieldErrs[q.field_key] = err
      }
      items.push({
        field_key: q.field_key,
        answer: present ? draft.answer : null,
        confirmed: draft.confirmed,
      })
    }

    if (Object.keys(fieldErrs).length > 0) {
      setValidationErrors(fieldErrs)
      setError('Please fix the highlighted validation errors before saving.')
      return null
    }

    return items
  }

  const handleSaveDraft = async () => {
    const items = collectSavePayload()
    if (!items) return

    if (items.length === 0) {
      const reqErrs: Record<string, string> = {}
      for (const q of questions) {
        if (q.required && !hasAnswerValue(drafts[q.field_key]?.answer)) {
          reqErrs[q.field_key] = `Required question "${q.question_text}" must be answered.`
        }
      }
      if (Object.keys(reqErrs).length > 0) {
        setValidationErrors(reqErrs)
        setError('Please answer required questions before saving.')
      } else {
        setError('Enter or update at least one answer before saving.')
      }
      return
    }

    setSaving(true)
    setError(null)
    setSuccessNotice(null)
    try {
      const res = await saveApplicationAnswers(sessionId, {
        answers: items,
        confirm_all_provided: false,
      })
      applyReviewResponse(res)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to save application answers.'
      setError(msg)
    } finally {
      setSaving(false)
    }
  }

  const handleSaveSingle = async (q: ApplicationQuestion) => {
    const draft = drafts[q.field_key]
    const err = validateQuestionDraft(q, draft)
    if (err) {
      setValidationErrors((prev) => ({ ...prev, [q.field_key]: err }))
      return
    }

    setSavingKey(q.field_key)
    setError(null)
    setSuccessNotice(null)
    try {
      const res = await updateSingleAnswer(sessionId, q.field_key, {
        answer: hasAnswerValue(draft?.answer) ? draft?.answer : null,
        confirmed: Boolean(draft?.confirmed),
      })
      applyReviewResponse(res)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to update answer.'
      setError(msg)
    } finally {
      setSavingKey(null)
    }
  }

  const handleConfirmAll = async () => {
    const reqErrs: Record<string, string> = {}
    for (const q of questions) {
      const draft = drafts[q.field_key]
      const err = validateQuestionDraft(q, draft)
      if (err) {
        reqErrs[q.field_key] = err
      }
    }
    if (Object.keys(reqErrs).length > 0) {
      setValidationErrors(reqErrs)
      setError('All required questions must be validly answered before confirming.')
      return
    }

    setConfirming(true)
    setError(null)
    setSuccessNotice(null)
    try {
      const dirtyItems: AnswerSubmissionItem[] = []
      for (const q of questions) {
        const draft = drafts[q.field_key]
        if (draft?.dirty && hasAnswerValue(draft.answer)) {
          dirtyItems.push({
            field_key: q.field_key,
            answer: draft.answer,
            confirmed: true,
          })
        }
      }
      if (dirtyItems.length > 0) {
        await saveApplicationAnswers(sessionId, {
          answers: dirtyItems,
          confirm_all_provided: true,
        })
      }
      const res = await confirmApplicationAnswers(sessionId, {
        confirm_all_answered: true,
      })
      applyReviewResponse(res)
    } catch (err: unknown) {
      const msg =
        err instanceof AutofillError || err instanceof Error
          ? err.message
          : 'Failed to confirm reviewed answers.'
      setError(msg)
    } finally {
      setConfirming(false)
    }
  }

  const filteredQuestions = questions.filter((q) => {
    const draft = drafts[q.field_key]
    const present = hasAnswerValue(draft?.answer)
    if (filterMode === 'unanswered') return !present
    if (filterMode === 'unconfirmed') return !draft?.confirmed
    return true
  })

  if (loading) {
    return (
      <div
        className="rounded-lg border border-border p-6 flex items-center justify-center gap-2 text-xs text-muted-foreground"
        data-testid="review-loading"
      >
        <Loader2 className="h-4 w-4 animate-spin text-primary" aria-hidden="true" />
        <span>Loading screening questions and verified suggestions...</span>
      </div>
    )
  }

  return (
    <div className="space-y-4" data-testid="autofill-review-section">
      {/* Draft Non-Submission Safety Banner */}
      <div className="rounded-lg border border-blue-500/20 bg-blue-500/5 p-3 text-xs text-muted-foreground flex items-start gap-2">
        <ShieldCheck className="h-4 w-4 text-primary shrink-0 mt-0.5" aria-hidden="true" />
        <span>
          Review and confirm missing screening answers here. Answers are saved strictly as a reviewed draft — CareerLens will never submit the external application without explicit final confirmation in the next step.
        </span>
      </div>

      {/* Review Summary Telemetry */}
      {summary && (
        <div
          className="grid grid-cols-2 sm:grid-cols-4 gap-3"
          data-testid="review-summary-metrics"
        >
          <div className="rounded-lg border border-border bg-card p-3">
            <span className="text-[11px] text-muted-foreground block">Questions</span>
            <span className="text-lg font-bold text-foreground">
              {summary.total_questions}
            </span>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <span className="text-[11px] text-muted-foreground block">Answered</span>
            <span className="text-lg font-bold text-primary">
              {summary.answered_count} / {summary.total_questions}
            </span>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <span className="text-[11px] text-muted-foreground block">Confirmed</span>
            <span className="text-lg font-bold text-emerald-600 dark:text-emerald-400">
              {summary.confirmed_count} / {summary.total_questions}
            </span>
          </div>
          <div className="rounded-lg border border-border bg-card p-3">
            <span className="text-[11px] text-muted-foreground block">
              Unanswered Required
            </span>
            <span
              className={`text-lg font-bold ${
                summary.unanswered_required_count > 0
                  ? 'text-rose-600 dark:text-rose-400'
                  : 'text-emerald-600 dark:text-emerald-400'
              }`}
            >
              {summary.unanswered_required_count}
            </span>
          </div>
        </div>
      )}

      {/* Unanswered Required Questions Alert */}
      {summary && summary.unanswered_required_questions.length > 0 && (
        <div
          className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-3 space-y-1.5 text-xs"
          data-testid="review-unanswered-required"
        >
          <p className="font-semibold text-rose-700 dark:text-rose-400 flex items-center gap-1.5">
            <AlertCircle className="h-4 w-4" aria-hidden="true" />
            Unanswered Required Questions ({summary.unanswered_required_questions.length})
          </p>
          <ul className="list-disc pl-5 text-muted-foreground space-y-0.5">
            {summary.unanswered_required_questions.map((u) => (
              <li key={u.field_key}>
                <span className="font-medium text-foreground">{u.question_text}</span> (
                {formatCategoryLabel(u.question_category)})
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Error & Success States */}
      {error && (
        <div
          role="alert"
          data-testid="review-error-alert"
          className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive flex items-start gap-2"
        >
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
          <span>{error}</span>
        </div>
      )}

      {successNotice && (
        <div
          role="status"
          data-testid="review-draft-notice"
          className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs text-emerald-800 dark:text-emerald-300 flex items-start gap-2"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" aria-hidden="true" />
          <div>
            <p className="font-semibold">{successNotice}</p>
            {summary?.ready_for_confirmation && (
              <p className="text-[11px] mt-0.5">
                All required questions are answered and confirmed for candidate review.
              </p>
            )}
          </div>
        </div>
      )}

      {/* Filter & Refresh Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            size="sm"
            variant={filterMode === 'all' ? 'default' : 'outline'}
            className="h-7 text-xs"
            onClick={() => setFilterMode('all')}
          >
            All ({questions.length})
          </Button>
          <Button
            type="button"
            size="sm"
            variant={filterMode === 'unanswered' ? 'default' : 'outline'}
            className="h-7 text-xs"
            onClick={() => setFilterMode('unanswered')}
          >
            Unanswered (
            {questions.filter((q) => !hasAnswerValue(drafts[q.field_key]?.answer)).length})
          </Button>
          <Button
            type="button"
            size="sm"
            variant={filterMode === 'unconfirmed' ? 'default' : 'outline'}
            className="h-7 text-xs"
            onClick={() => setFilterMode('unconfirmed')}
          >
            Needs Confirmation (
            {questions.filter((q) => !drafts[q.field_key]?.confirmed).length})
          </Button>
        </div>

        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-7 text-xs"
          onClick={() => void loadQuestions()}
          disabled={loading || saving || confirming}
        >
          <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
          Refresh Questions
        </Button>
      </div>

      {/* Empty Question List */}
      {filteredQuestions.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border p-5 text-center text-xs text-muted-foreground">
          {questions.length === 0
            ? 'No unanswered or screening questions detected for this application form.'
            : 'No questions match the selected filter.'}
        </div>
      ) : (
        <div className="space-y-3" data-testid="questions-list">
          {filteredQuestions.map((q) => {
            const draft = drafts[q.field_key] || {
              answer: null,
              confirmed: false,
              dirty: false,
            }
            const fieldErr = validationErrors[q.field_key]
            const inputId = `question-input-${q.field_key}`

            return (
              <div
                key={q.field_key}
                data-testid={`question-card-${q.field_key}`}
                className="rounded-lg border border-border bg-card p-3.5 space-y-2.5 text-xs"
              >
                {/* Question Header & Classification */}
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1">
                    <label
                      htmlFor={inputId}
                      className="font-semibold text-foreground block text-sm"
                    >
                      {q.question_text}
                      {q.required && (
                        <span className="text-rose-600 dark:text-rose-400 ml-1">*</span>
                      )}
                    </label>
                    {q.description && (
                      <p className="text-[11px] text-muted-foreground">{q.description}</p>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge variant="outline" className="text-[10px] capitalize">
                      {formatCategoryLabel(q.question_category)}
                    </Badge>
                    <Badge variant="secondary" className="text-[10px]">
                      {q.question_type}
                    </Badge>
                    {q.is_ai_generated ? (
                      <Badge variant="secondary" className="text-[10px]">
                        AI Suggestion
                      </Badge>
                    ) : q.answer_source === 'candidate_provided' ? (
                      <Badge variant="default" className="text-[10px]">
                        Candidate Provided
                      </Badge>
                    ) : q.suggestion_source !== 'none' ? (
                      <Badge variant="secondary" className="text-[10px]">
                        Profile Suggestion
                      </Badge>
                    ) : (
                      <Badge variant="outline" className="text-[10px]">
                        Needs Input
                      </Badge>
                    )}
                    {q.is_uncertain && (
                      <Badge
                        variant="outline"
                        className="text-[10px] border-amber-500/40 text-amber-700 dark:text-amber-300"
                      >
                        <AlertTriangle className="mr-1 h-3 w-3" aria-hidden="true" />
                        Uncertain
                      </Badge>
                    )}
                    {draft.confirmed && (
                      <Badge
                        variant="outline"
                        className="text-[10px] border-emerald-500/40 text-emerald-700 dark:text-emerald-300"
                      >
                        Confirmed
                      </Badge>
                    )}
                  </div>
                </div>

                {/* Suggested Answer & Source Context */}
                {(q.suggested_answer !== null && q.suggested_answer !== undefined) ||
                q.suggestion_reason ? (
                  <div className="rounded border border-border/70 bg-muted/30 p-2 text-[11px] text-muted-foreground flex flex-wrap items-center justify-between gap-2">
                    <div>
                      {q.suggested_answer !== null && q.suggested_answer !== undefined && (
                        <p className="text-foreground">
                          <span className="font-medium">
                            {q.is_ai_generated ? 'AI Suggestion' : 'Verified Suggestion'} (
                            {q.suggestion_source}):
                          </span>{' '}
                          {formatSuggestionDisplay(q)}
                        </p>
                      )}
                      {q.suggestion_reason && <p>{q.suggestion_reason}</p>}
                    </div>
                    {q.suggested_answer !== null && q.suggested_answer !== undefined && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-6 text-[11px]"
                        disabled={isDisabledSession}
                        onClick={() => updateDraftValue(q.field_key, q.suggested_answer)}
                      >
                        Use Suggestion
                      </Button>
                    )}
                  </div>
                ) : null}

                {/* Dynamic Input Control */}
                {q.question_type === 'long_answer' && (
                  <textarea
                    id={inputId}
                    rows={3}
                    value={typeof draft.answer === 'string' ? draft.answer : ''}
                    placeholder={q.placeholder || 'Enter your response...'}
                    disabled={isDisabledSession}
                    onChange={(e) => updateDraftValue(q.field_key, e.target.value)}
                    className="w-full rounded-md border border-input bg-background px-3 py-2 text-xs text-foreground shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  />
                )}

                {q.question_type === 'yes_no' && (
                  <div className="flex items-center gap-2" id={inputId}>
                    {(['Yes', 'No'] as const).map((choice) => {
                      const selected =
                        String(draft.answer ?? '').toLowerCase() === choice.toLowerCase() ||
                        (draft.answer === true && choice === 'Yes') ||
                        (draft.answer === false && choice === 'No')
                      return (
                        <Button
                          key={choice}
                          type="button"
                          size="sm"
                          variant={selected ? 'default' : 'outline'}
                          className="h-7 text-xs"
                          disabled={isDisabledSession}
                          onClick={() => updateDraftValue(q.field_key, choice)}
                        >
                          {choice}
                        </Button>
                      )
                    })}
                  </div>
                )}

                {q.question_type === 'single_choice' && (
                  <select
                    id={inputId}
                    value={typeof draft.answer === 'string' ? draft.answer : ''}
                    disabled={isDisabledSession}
                    onChange={(e) =>
                      updateDraftValue(
                        q.field_key,
                        e.target.value === '' ? null : e.target.value
                      )
                    }
                    className="w-full rounded-md border border-input bg-background px-3 py-1.5 text-xs text-foreground shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  >
                    <option value="">Select an option...</option>
                    {q.options.map((opt) => (
                      <option key={opt.value || opt.label} value={opt.value || opt.label}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                )}

                {q.question_type === 'multiple_choice' && (
                  <div id={inputId} className="space-y-1.5">
                    {q.options.map((opt) => {
                      const optVal = opt.value || opt.label
                      const currentArr = Array.isArray(draft.answer)
                        ? draft.answer.map(String)
                        : []
                      const isChecked = currentArr.includes(optVal)
                      return (
                        <label
                          key={optVal}
                          className="flex items-center gap-2 text-xs text-foreground cursor-pointer"
                        >
                          <input
                            type="checkbox"
                            checked={isChecked}
                            disabled={isDisabledSession}
                            onChange={(e) => {
                              const nextArr = e.target.checked
                                ? [...currentArr, optVal]
                                : currentArr.filter((x) => x !== optVal)
                              updateDraftValue(q.field_key, nextArr)
                            }}
                          />
                          <span>{opt.label}</span>
                        </label>
                      )
                    })}
                  </div>
                )}

                {q.question_type === 'numeric' && (
                  <input
                    id={inputId}
                    type="number"
                    min={0}
                    step="any"
                    value={
                      draft.answer !== null && draft.answer !== undefined
                        ? String(draft.answer)
                        : ''
                    }
                    placeholder={q.placeholder || 'Enter a number...'}
                    disabled={isDisabledSession}
                    onChange={(e) => updateDraftValue(q.field_key, e.target.value)}
                    className="w-full rounded-md border border-input bg-background px-3 py-1.5 text-xs text-foreground shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  />
                )}

                {q.question_type === 'date' && (
                  <input
                    id={inputId}
                    type="date"
                    value={typeof draft.answer === 'string' ? draft.answer : ''}
                    disabled={isDisabledSession}
                    onChange={(e) => updateDraftValue(q.field_key, e.target.value)}
                    className="w-full rounded-md border border-input bg-background px-3 py-1.5 text-xs text-foreground shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  />
                )}

                {q.question_type === 'text' && (
                  <input
                    id={inputId}
                    type="text"
                    value={typeof draft.answer === 'string' ? draft.answer : ''}
                    placeholder={q.placeholder || 'Enter your answer...'}
                    disabled={isDisabledSession}
                    onChange={(e) => updateDraftValue(q.field_key, e.target.value)}
                    className="w-full rounded-md border border-input bg-background px-3 py-1.5 text-xs text-foreground shadow-sm focus:outline-none focus:ring-1 focus:ring-ring"
                  />
                )}

                {fieldErr && (
                  <p
                    className="text-[11px] text-destructive font-medium"
                    data-testid={`question-error-${q.field_key}`}
                  >
                    {fieldErr}
                  </p>
                )}

                {/* Per-Question Confirmation & Quick Save */}
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <label className="flex items-center gap-2 text-[11px] text-muted-foreground cursor-pointer">
                    <input
                      type="checkbox"
                      checked={draft.confirmed}
                      disabled={isDisabledSession || !hasAnswerValue(draft.answer)}
                      onChange={(e) =>
                        updateDraftValue(q.field_key, draft.answer, e.target.checked)
                      }
                      aria-label={`Confirm field ${q.field_key}`}
                    />
                    <span>Mark answer as confirmed</span>
                  </label>

                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 text-[11px]"
                    disabled={
                      isDisabledSession ||
                      savingKey === q.field_key ||
                      saving ||
                      confirming
                    }
                    onClick={() => void handleSaveSingle(q)}
                    data-testid={`save-single-${q.field_key}`}
                  >
                    {savingKey === q.field_key ? 'Saving...' : 'Save Answer'}
                  </Button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Batch Draft Save & Confirmation Actions (Never Submits Application) */}
      {questions.length > 0 && !isDisabledSession && (
        <div className="flex flex-wrap items-center gap-3 pt-2 border-t border-border/60">
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={saving || confirming}
            onClick={() => void handleSaveDraft()}
            data-testid="save-draft-answers-btn"
          >
            {saving ? (
              <>
                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                Saving Draft...
              </>
            ) : (
              <>
                <Save className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                Save Draft Answers
              </>
            )}
          </Button>

          <Button
            type="button"
            size="sm"
            disabled={saving || confirming}
            onClick={() => void handleConfirmAll()}
            data-testid="confirm-review-answers-btn"
          >
            {confirming ? (
              <>
                <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                Confirming Answers...
              </>
            ) : (
              <>
                <ClipboardCheck className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                Confirm Reviewed Answers
              </>
            )}
          </Button>
        </div>
      )}
    </div>
  )
}
