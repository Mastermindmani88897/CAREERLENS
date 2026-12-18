import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { AutofillPreparationPanel } from '@/components/autofill/AutofillPreparationPanel'
import * as autofillService from '@/services/autofillService'
import { renderWithRouter } from '@/test/test-utils'

describe('Phase 36 Single-Opportunity Application Workflow UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('displays single-active-application lock banner and allows cancelling the other session', async () => {
    const user = userEvent.setup()
    vi.spyOn(autofillService, 'getAutofillCapabilities')
      .mockResolvedValueOnce({
        autofill_enabled: true,
        worker_configured: true,
        browser_automation_available: true,
        manual_preparation_available: true,
        single_application_only: true,
        supported_ats_providers: ['greenhouse', 'lever', 'direct_career'],
        allowed_ats_domains: ['boards.greenhouse.io'],
        active_session: {
          session_id: 'sess-other-1',
          opportunity_id: 'opp-other-99',
          opportunity_title: 'Staff Backend Role',
          status: 'fields_populated',
        },
        reason: 'Worker connected.',
      })
      .mockResolvedValueOnce({
        autofill_enabled: true,
        worker_configured: true,
        browser_automation_available: true,
        manual_preparation_available: true,
        single_application_only: true,
        supported_ats_providers: ['greenhouse', 'lever', 'direct_career'],
        allowed_ats_domains: ['boards.greenhouse.io'],
        active_session: null,
        reason: 'Worker connected.',
      })
    vi.spyOn(autofillService, 'listAutofillSessions').mockResolvedValue({
      items: [],
      total: 0,
    })
    const cancelSpy = vi
      .spyOn(autofillService, 'cancelAutofillSession')
      .mockResolvedValue({
        id: 'sess-other-1',
        candidate_profile_id: 'prof-1',
        opportunity_id: 'opp-other-99',
        ats_provider: 'greenhouse',
        target_url: 'https://boards.greenhouse.io/acme/jobs/99',
        status: 'cancelled',
        normalized_payload: {},
        missing_fields: [],
        diagnostic_metadata: {},
        expires_at: new Date().toISOString(),
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        detected_fields: [],
        field_mappings: [],
        missing_required_fields: [],
        uncertain_mappings: [],
        questions: [],
      })

    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-current-1"
        jobUrl="https://boards.greenhouse.io/acme/jobs/1"
        isAuthenticated={true}
      />
    )

    const lockBanner = await screen.findByTestId('active-application-lock-banner')
    expect(lockBanner).toHaveTextContent('Staff Backend Role')
    await user.click(screen.getByRole('button', { name: /Cancel Active Session/i }))

    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith('sess-other-1')
      expect(
        screen.queryByTestId('active-application-lock-banner')
      ).not.toBeInTheDocument()
    })
  })

  it('starts automated single-opportunity application, fills user answers, and verifies portal submission', async () => {
    const user = userEvent.setup()
    const onUpdated = vi.fn()

    vi.spyOn(autofillService, 'getAutofillCapabilities').mockResolvedValue({
      autofill_enabled: true,
      worker_configured: true,
      browser_automation_available: true,
      manual_preparation_available: true,
      single_application_only: true,
      supported_ats_providers: ['greenhouse', 'lever', 'direct_career'],
      allowed_ats_domains: ['boards.greenhouse.io'],
      active_session: null,
      reason: 'Standalone worker ready.',
    })
    vi.spyOn(autofillService, 'listAutofillSessions').mockResolvedValue({
      items: [],
      total: 0,
    })

    vi.spyOn(autofillService, 'applySingleOpportunity').mockResolvedValue({
      session_id: 'sess-single-1',
      opportunity_id: 'opp-1',
      opportunity_title: 'Platform Engineer',
      opportunity_company: 'Acme',
      target_url: 'https://boards.greenhouse.io/acme/jobs/1',
      portal_provider: 'greenhouse',
      session_status: 'awaiting_candidate_action',
      workflow_stage: 'awaiting_user_information',
      browser_automation_available: true,
      browser_automation_used: true,
      manual_continue_required: false,
      form_detected: true,
      detected_fields: [],
      field_mappings: [],
      missing_mandatory_fields: [],
      questions: [
        {
          field_key: 'work_auth',
          question_text: 'Work Authorization',
          field_type: 'text',
          question_type: 'text',
          question_category: 'work_authorization',
          required: true,
          options: [],
          mapping_status: 'unmapped',
          suggestion_source: 'none',
          is_ai_generated: false,
          is_uncertain: false,
          answer_source: 'none',
          confirmed: false,
        },
      ],
      saved_answers: {},
      execution_summary: {
        total_detected_fields: 5,
        filled_count: 4,
        verified_count: 4,
        skipped_count: 1,
        failed_count: 0,
        resume_attachment_status: 'attached_verified',
        submitted: false,
      },
      resume_attachment: {
        status: 'attached_verified',
        filename: 'jordan_cv.pdf',
      },
      linked_application_id: 'app-1',
      linked_application_status: 'saved',
      verification_evidence: [],
      guidance_message: 'Fill missing Work Authorization below.',
      expires_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    })

    vi.spyOn(autofillService, 'applySingleOpportunityAnswers').mockResolvedValue({
      session_id: 'sess-single-1',
      opportunity_id: 'opp-1',
      opportunity_title: 'Platform Engineer',
      opportunity_company: 'Acme',
      target_url: 'https://boards.greenhouse.io/acme/jobs/1',
      portal_provider: 'greenhouse',
      session_status: 'candidate_review',
      workflow_stage: 'ready_for_review',
      browser_automation_available: true,
      browser_automation_used: true,
      manual_continue_required: false,
      form_detected: true,
      detected_fields: [],
      field_mappings: [],
      missing_mandatory_fields: [],
      questions: [],
      saved_answers: { work_auth: 'Authorized', cover_letter: 'Ready to contribute.' },
      execution_summary: {
        total_detected_fields: 5,
        filled_count: 5,
        verified_count: 5,
        skipped_count: 0,
        failed_count: 0,
        resume_attachment_status: 'attached_verified',
        submitted: false,
      },
      resume_attachment: { status: 'attached_verified', filename: 'jordan_cv.pdf' },
      linked_application_id: 'app-1',
      linked_application_status: 'saved',
      verification_evidence: [],
      guidance_message:
        'Review the form, press Submit directly on the portal, then verify confirmation.',
      expires_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    })

    vi.spyOn(autofillService, 'verifyPortalSubmission').mockResolvedValue({
      session_id: 'sess-single-1',
      opportunity_id: 'opp-1',
      opportunity_title: 'Platform Engineer',
      opportunity_company: 'Acme',
      target_url: 'https://boards.greenhouse.io/acme/jobs/1',
      portal_provider: 'greenhouse',
      session_status: 'submitted_verified',
      workflow_stage: 'submitted_verified',
      browser_automation_available: true,
      browser_automation_used: true,
      manual_continue_required: false,
      form_detected: true,
      detected_fields: [],
      field_mappings: [],
      missing_mandatory_fields: [],
      questions: [],
      saved_answers: { work_auth: 'Authorized' },
      linked_application_id: 'app-1',
      linked_application_status: 'applied',
      verification_status: 'submitted_verified',
      confirmation_reference: 'GH-36-REAL99',
      verification_evidence: ['Confirmation ID GH-36-REAL99 observed.'],
      guidance_message: 'Employer submission confirmed and application tracking updated.',
      expires_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    })

    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-1"
        jobUrl="https://boards.greenhouse.io/acme/jobs/1"
        isAuthenticated={true}
        onApplicationUpdated={onUpdated}
      />
    )

    const applyBtn = await screen.findByTestId('apply-single-opportunity-btn')
    await user.click(applyBtn)

    const card = await screen.findByTestId('single-application-workflow-card')
    expect(card).toHaveTextContent('Platform Engineer')
    expect(card).toHaveTextContent('Tracking: saved')

    await user.type(screen.getByLabelText(/Work Authorization/i), 'Authorized')
    await user.click(screen.getByTestId('apply-single-answers-btn'))

    await waitFor(() => {
      expect(card).toHaveTextContent(/ready for review/i)
    })

    await user.click(screen.getByTestId('verify-portal-submission-btn'))
    const evidence = await screen.findByTestId('single-verification-evidence')
    expect(evidence).toHaveTextContent('GH-36-REAL99')
    expect(onUpdated).toHaveBeenCalled()
  })
})
