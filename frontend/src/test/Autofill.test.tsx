import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AutofillPreparationPanel } from '@/components/autofill/AutofillPreparationPanel'
import * as autofillService from '@/services/autofillService'
import { renderWithRouter } from '@/test/test-utils'
import type {
  ApplicationQuestionsResponse,
  AutofillExecutionResponse,
  AutofillPreviewResponse,
  AutofillSessionResponse,
  ReviewSummaryResponse,
} from '@/types/autofill'

const mockSession: AutofillSessionResponse = {
  id: 'sess-273-001',
  candidate_profile_id: 'prof-001',
  opportunity_id: 'opp-001',
  resume_id: 'res-001',
  ats_provider: 'greenhouse',
  target_url: 'https://boards.greenhouse.io/acme/jobs/12345',
  status: 'data_mapped',
  normalized_payload: {},
  missing_fields: ['screening.work_authorization_status'],
  diagnostic_metadata: {},
  expires_at: '2026-12-31T23:59:59Z',
  created_at: '2026-12-16T10:00:00Z',
  updated_at: '2026-12-16T10:00:00Z',
}

const mockPreview: AutofillPreviewResponse = {
  session_id: 'sess-273-001',
  opportunity_id: 'opp-001',
  ats_provider: 'greenhouse',
  target_url: 'https://boards.greenhouse.io/acme/jobs/12345',
  page_url: 'https://boards.greenhouse.io/acme/jobs/12345',
  page_title: 'Senior Backend Engineer at Acme',
  status: 'candidate_review',
  form_detected: true,
  inspected_at: '2026-12-16T10:01:00Z',
  detected_fields: [
    {
      field_key: 'first_name',
      field_type: 'text',
      label: 'First Name',
      accessible_name: 'First Name',
      required: true,
      placeholder: 'Enter first name',
      options: [],
      locator_strategy: {
        strategy: 'label',
        value: 'First Name',
        fallback_selectors: ['#first_name'],
      },
    },
    {
      field_key: 'website',
      field_type: 'url',
      label: 'Website',
      accessible_name: 'Website',
      required: false,
      options: [],
    },
    {
      field_key: 'work_auth',
      field_type: 'radio',
      label: 'Are you legally authorized to work?',
      accessible_name: 'Are you legally authorized to work?',
      required: true,
      options: [
        { value: 'yes', label: 'Yes' },
        { value: 'no', label: 'No' },
      ],
    },
  ],
  field_mappings: [
    {
      field_key: 'first_name',
      label: 'First Name',
      field_type: 'text',
      required: true,
      candidate_source: 'contact.first_name',
      mapped_value: 'Ada',
      confidence: 'high',
      mapping_status: 'mapped',
      requires_review: false,
    },
    {
      field_key: 'website',
      label: 'Website',
      field_type: 'url',
      required: false,
      candidate_source: 'contact.portfolio_url',
      mapped_value: 'https://ada.dev',
      confidence: 'medium',
      mapping_status: 'uncertain',
      requires_review: true,
      reason: 'Generic website field; verify portfolio vs GitHub.',
    },
    {
      field_key: 'work_auth',
      label: 'Are you legally authorized to work?',
      field_type: 'radio',
      required: true,
      candidate_source: null,
      mapped_value: null,
      confidence: 'none',
      mapping_status: 'unmapped',
      requires_review: true,
      reason: 'Employer screening question requires explicit candidate answer.',
    },
  ],
  uncertain_mappings: [
    {
      field_key: 'website',
      label: 'Website',
      field_type: 'url',
      required: false,
      candidate_source: 'contact.portfolio_url',
      mapped_value: 'https://ada.dev',
      confidence: 'medium',
      mapping_status: 'uncertain',
      requires_review: true,
      reason: 'Generic website field; verify portfolio vs GitHub.',
    },
  ],
  missing_required_fields: [
    {
      field_key: 'work_auth',
      label: 'Are you legally authorized to work?',
      field_type: 'radio',
      candidate_source: null,
      reason: 'Employer screening question requires explicit candidate answer.',
    },
  ],
  summary: {
    total_detected_fields: 3,
    mapped_count: 1,
    uncertain_count: 1,
    missing_required_count: 1,
    unmapped_count: 1,
    ready_for_review: true,
  },
  notes: [],
  expires_at: '2026-12-31T23:59:59Z',
}

const mockExecution: AutofillExecutionResponse = {
  session_id: 'sess-273-001',
  opportunity_id: 'opp-001',
  ats_provider: 'greenhouse',
  target_url: 'https://boards.greenhouse.io/acme/jobs/12345',
  page_url: 'https://boards.greenhouse.io/acme/jobs/12345',
  status: 'fields_populated',
  executed_at: '2026-12-16T10:02:00Z',
  summary: {
    total_detected_fields: 3,
    filled_count: 1,
    verified_count: 1,
    skipped_count: 1,
    failed_count: 1,
    resume_attachment_status: 'attached_verified',
    submitted: false,
  },
  resume_attachment: {
    status: 'attached_verified',
    resume_id: 'res-001',
    filename: 'ada_resume.pdf',
    file_type: 'pdf',
  },
  field_results: [
    {
      field_key: 'first_name',
      label: 'First Name',
      field_type: 'text',
      mapping_source: 'contact.first_name',
      status: 'verified',
      verified: true,
    },
    {
      field_key: 'website',
      label: 'Website',
      field_type: 'url',
      mapping_source: 'contact.portfolio_url',
      status: 'skipped_uncertain_mapping',
      reason: 'Generic website field; verify portfolio vs GitHub.',
      verified: false,
    },
    {
      field_key: 'work_auth',
      label: 'Are you legally authorized to work?',
      field_type: 'radio',
      mapping_source: null,
      status: 'failed',
      reason: 'Control could not be resolved.',
      verified: false,
    },
  ],
  submitted: false,
  notice:
    'Application form fields have been populated for candidate review. External application was NOT submitted.',
}

describe('Phase 27.3 AutofillPreparationPanel & Service', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    localStorage.setItem('access_token', 'jwt.test.token')
  })

  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('prompts unauthenticated user to sign in', () => {
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={false}
      />
    )

    expect(
      screen.getByText(/Sign in to prepare an autofill session/i)
    ).toBeInTheDocument()
  })

  it('prepares session, runs Playwright inspection, displays preview tabs, and cancels session', async () => {
    const prepSpy = vi
      .spyOn(autofillService, 'prepareAutofillSession')
      .mockResolvedValueOnce(mockSession)
    const inspSpy = vi
      .spyOn(autofillService, 'inspectAutofillSession')
      .mockResolvedValueOnce(mockPreview)
    const cancelSpy = vi
      .spyOn(autofillService, 'cancelAutofillSession')
      .mockResolvedValueOnce({ ...mockSession, status: 'cancelled' })

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={true}
      />
    )

    await user.click(screen.getByTestId('prepare-autofill-btn'))
    expect(prepSpy).toHaveBeenCalledWith('opp-001')

    expect(
      await screen.findByTestId('inspect-autofill-btn')
    ).toBeInTheDocument()
    await user.click(screen.getByTestId('inspect-autofill-btn'))
    expect(inspSpy).toHaveBeenCalledWith('sess-273-001')

    expect(
      await screen.findByTestId('autofill-preview-section')
    ).toBeInTheDocument()
    expect(screen.getByTestId('autofill-missing-required')).toBeInTheDocument()
    expect(screen.getByTestId('autofill-uncertain-mappings')).toBeInTheDocument()
    expect(screen.getByText('Ada')).toBeInTheDocument()

    // Switch to Detected Form Fields tab
    await user.click(
      screen.getByRole('button', { name: /Detected Form Fields \(3\)/i })
    )
    expect(
      screen.getByText(/Placeholder: Enter first name/i)
    ).toBeInTheDocument()

    // Cancel session
    await user.click(screen.getByTestId('cancel-autofill-btn'))
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('sess-273-001')
    })
    expect(screen.getByTestId('autofill-session-status')).toHaveTextContent(
      'cancelled'
    )
  })

  it('displays error banner and retry button when inspection fails (e.g. CAPTCHA/timeout)', async () => {
    vi.spyOn(autofillService, 'prepareAutofillSession').mockResolvedValueOnce(
      mockSession
    )
    const inspSpy = vi
      .spyOn(autofillService, 'inspectAutofillSession')
      .mockRejectedValueOnce(
        new autofillService.AutofillError(
          'External application page presented a CAPTCHA or anti-bot verification gate.',
          422
        )
      )
      .mockResolvedValueOnce(mockPreview)

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={true}
      />
    )

    await user.click(screen.getByTestId('prepare-autofill-btn'))
    await user.click(await screen.findByTestId('inspect-autofill-btn'))

    const alert = await screen.findByTestId('autofill-error-alert')
    expect(alert).toHaveTextContent(/CAPTCHA/i)

    await user.click(screen.getByRole('button', { name: /Retry/i }))
    await waitFor(() => {
      expect(inspSpy).toHaveBeenCalledTimes(2)
    })
    expect(
      await screen.findByTestId('autofill-preview-section')
    ).toBeInTheDocument()
  })

  it('autofillService inspectAutofillSession posts to /api/v1/autofill/{id}/inspect', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(JSON.stringify(mockPreview), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    )

    const res = await autofillService.inspectAutofillSession('sess-273-001')
    expect(res.summary.total_detected_fields).toBe(3)
    expect(fetchSpy).toHaveBeenCalledWith(
      '/api/v1/autofill/sess-273-001/inspect',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt.test.token',
        }),
      })
    )
  })

  it('starts autofill execution, shows progress, renders filled/skipped/failed/resume status, and handles errors', async () => {
    vi.spyOn(autofillService, 'prepareAutofillSession').mockResolvedValueOnce(
      mockSession
    )
    vi.spyOn(autofillService, 'inspectAutofillSession').mockResolvedValueOnce(
      mockPreview
    )

    let resolveExec!: (val: AutofillExecutionResponse) => void
    const pendingExec = new Promise<AutofillExecutionResponse>((resolve) => {
      resolveExec = resolve
    })
    const execSpy = vi
      .spyOn(autofillService, 'executeAutofillSession')
      .mockReturnValueOnce(pendingExec)
      .mockRejectedValueOnce(
        new autofillService.AutofillError('Execution timed out.', 422)
      )

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={true}
      />
    )

    await user.click(screen.getByTestId('prepare-autofill-btn'))
    await user.click(await screen.findByTestId('inspect-autofill-btn'))

    const startBtn = await screen.findByTestId('start-autofill-btn')
    await user.click(startBtn)

    expect(
      await screen.findByTestId('autofill-execution-progress')
    ).toBeInTheDocument()
    expect(execSpy).toHaveBeenCalledWith('sess-273-001', { force: false })

    resolveExec(mockExecution)

    expect(
      await screen.findByTestId('autofill-execution-section')
    ).toBeInTheDocument()
    expect(screen.getByText(/External application was NOT submitted/i)).toBeInTheDocument()
    expect(screen.getByTestId('autofill-resume-status')).toHaveTextContent(
      'ada_resume.pdf'
    )
    expect(screen.getByTestId('autofill-resume-status')).toHaveTextContent(
      'attached_verified'
    )
    expect(screen.getByTestId('execution-results-list')).toHaveTextContent(
      'Populated Fields (1)'
    )
    expect(screen.getByTestId('execution-results-list')).toHaveTextContent(
      'Skipped Fields (1)'
    )
    expect(screen.getByTestId('execution-results-list')).toHaveTextContent(
      'Failed Fields (1)'
    )

    // Trigger re-run error state
    await user.click(screen.getByTestId('start-autofill-btn'))
    expect(await screen.findByTestId('autofill-error-alert')).toHaveTextContent(
      'Execution timed out.'
    )
  })

  it('loads screening questions, validates required answers, saves draft, and confirms review without submitting', async () => {
    const initialQuestions: ApplicationQuestionsResponse = {
      session_id: 'sess-273-001',
      status: 'candidate_review',
      questions: [
        {
          field_key: 'work_auth',
          question_text: 'Are you legally authorized to work?',
          field_type: 'radio',
          question_type: 'yes_no',
          question_category: 'work_authorization',
          required: true,
          options: [
            { value: 'yes', label: 'Yes' },
            { value: 'no', label: 'No' },
          ],
          mapping_status: 'missing',
          suggested_answer: null,
          suggestion_source: 'none',
          is_ai_generated: false,
          is_uncertain: false,
          suggestion_reason: 'Work authorization cannot be inferred automatically.',
          answer: null,
          answer_source: 'none',
          confirmed: false,
        },
        {
          field_key: 'school',
          question_text: 'University / College',
          field_type: 'text',
          question_type: 'text',
          question_category: 'education',
          required: false,
          options: [],
          mapping_status: 'uncertain',
          suggested_answer: 'Oxford University',
          suggestion_source: 'candidate_profile',
          is_ai_generated: false,
          is_uncertain: true,
          suggestion_reason: 'Matched from your candidate profile education.',
          answer: 'Oxford University',
          answer_source: 'profile_suggested',
          confirmed: false,
        },
      ],
      summary: {
        total_questions: 2,
        required_questions_count: 1,
        answered_count: 1,
        confirmed_count: 0,
        unanswered_required_count: 1,
        unanswered_required_questions: [
          {
            field_key: 'work_auth',
            question_text: 'Are you legally authorized to work?',
            question_type: 'yes_no',
            question_category: 'work_authorization',
          },
        ],
        all_required_answered: false,
        all_required_confirmed: false,
        ready_for_confirmation: false,
        submitted: false,
      },
    }

    const savedReview: ReviewSummaryResponse = {
      session_id: 'sess-273-001',
      opportunity_id: 'opp-001',
      ats_provider: 'greenhouse',
      target_url: 'https://boards.greenhouse.io/acme/jobs/12345',
      status: 'candidate_review',
      reviewed_at: '2026-12-16T10:05:00Z',
      draft_saved: true,
      submitted: false,
      notice:
        'Candidate answers and review status have been saved as a draft. External application was NOT submitted.',
      summary: {
        total_questions: 2,
        required_questions_count: 1,
        answered_count: 2,
        confirmed_count: 2,
        unanswered_required_count: 0,
        unanswered_required_questions: [],
        all_required_answered: true,
        all_required_confirmed: true,
        ready_for_confirmation: true,
        submitted: false,
      },
      questions: [
        {
          ...initialQuestions.questions[0],
          answer: 'Yes',
          answer_source: 'candidate_provided',
          confirmed: true,
        },
        {
          ...initialQuestions.questions[1],
          answer: 'University of Oxford',
          answer_source: 'candidate_provided',
          is_uncertain: false,
          confirmed: true,
        },
      ],
    }

    vi.spyOn(autofillService, 'prepareAutofillSession').mockResolvedValueOnce(
      mockSession
    )
    vi.spyOn(autofillService, 'inspectAutofillSession').mockResolvedValueOnce(
      mockPreview
    )
    vi.spyOn(autofillService, 'getApplicationQuestions').mockResolvedValueOnce(
      initialQuestions
    )
    const saveSpy = vi
      .spyOn(autofillService, 'saveApplicationAnswers')
      .mockResolvedValueOnce(savedReview)
    const confirmSpy = vi
      .spyOn(autofillService, 'confirmApplicationAnswers')
      .mockResolvedValueOnce(savedReview)

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={true}
      />
    )

    await user.click(screen.getByTestId('prepare-autofill-btn'))
    await user.click(await screen.findByTestId('inspect-autofill-btn'))

    const questionsTab = await screen.findByTestId('tab-questions-review')
    await user.click(questionsTab)

    expect(
      await screen.findByTestId('autofill-review-section')
    ).toBeInTheDocument()
    expect(screen.getByTestId('review-unanswered-required')).toHaveTextContent(
      'Are you legally authorized to work?'
    )
    expect(screen.getByTestId('question-card-school')).toHaveTextContent(
      'Profile Suggestion'
    )
    expect(screen.getByTestId('question-card-school')).toHaveTextContent(
      'Uncertain'
    )

    // Validation prevents confirming while required question is unanswered
    await user.click(screen.getByTestId('confirm-review-answers-btn'))
    expect(await screen.findByTestId('review-error-alert')).toHaveTextContent(
      'All required questions must be validly answered before confirming.'
    )
    expect(
      screen.getByTestId('question-error-work_auth')
    ).toBeInTheDocument()

    // Provide required Yes/No answer and edit suggested school
    const workAuthCard = screen.getByTestId('question-card-work_auth')
    const yesBtn = workAuthCard.querySelector('button')
    expect(yesBtn).not.toBeNull()
    await user.click(yesBtn as HTMLButtonElement)

    const schoolInput = screen.getByLabelText(/^University \/ College$/i)
    await user.clear(schoolInput)
    await user.type(schoolInput, 'University of Oxford')

    // Save draft then confirm review without submitting
    await user.click(screen.getByTestId('save-draft-answers-btn'))
    expect(saveSpy).toHaveBeenCalledTimes(1)
    expect(await screen.findByTestId('review-draft-notice')).toHaveTextContent(
      'External application was NOT submitted.'
    )

    await user.click(screen.getByTestId('confirm-review-answers-btn'))
    await waitFor(() => {
      expect(confirmSpy).toHaveBeenCalledWith('sess-273-001', {
        confirm_all_answered: true,
      })
    })
    expect(
      screen.getByText(/All required questions are answered and confirmed/i)
    ).toBeInTheDocument()
  })

  it('surfaces backend API error when saving reviewed answers fails', async () => {
    vi.spyOn(autofillService, 'prepareAutofillSession').mockResolvedValueOnce(
      mockSession
    )
    vi.spyOn(autofillService, 'inspectAutofillSession').mockResolvedValueOnce(
      mockPreview
    )
    vi.spyOn(autofillService, 'getApplicationQuestions').mockResolvedValueOnce({
      session_id: 'sess-273-001',
      status: 'candidate_review',
      questions: [
        {
          field_key: 'notice',
          question_text: 'Notice Period',
          field_type: 'text',
          question_type: 'text',
          question_category: 'availability_and_notice_period',
          required: false,
          options: [],
          mapping_status: 'unmapped',
          suggested_answer: null,
          suggestion_source: 'none',
          is_ai_generated: false,
          is_uncertain: false,
          answer: null,
          answer_source: 'none',
          confirmed: false,
        },
      ],
      summary: {
        total_questions: 1,
        required_questions_count: 0,
        answered_count: 0,
        confirmed_count: 0,
        unanswered_required_count: 0,
        unanswered_required_questions: [],
        all_required_answered: true,
        all_required_confirmed: true,
        ready_for_confirmation: true,
        submitted: false,
      },
    })
    vi.spyOn(autofillService, 'saveApplicationAnswers').mockRejectedValueOnce(
      new autofillService.AutofillError('Session expired during review.', 409)
    )

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-001"
        jobUrl="https://boards.greenhouse.io/acme/jobs/12345"
        isAuthenticated={true}
      />
    )

    await user.click(screen.getByTestId('prepare-autofill-btn'))
    await user.click(await screen.findByTestId('inspect-autofill-btn'))
    await user.click(await screen.findByTestId('tab-questions-review'))

    const noticeInput = await screen.findByLabelText(/Notice Period/i)
    await user.type(noticeInput, '2 weeks')
    await user.click(screen.getByTestId('save-draft-answers-btn'))

    expect(await screen.findByTestId('review-error-alert')).toHaveTextContent(
      'Session expired during review.'
    )
  })
})
