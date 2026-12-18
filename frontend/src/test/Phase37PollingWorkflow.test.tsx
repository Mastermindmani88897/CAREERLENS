import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AutofillPreparationPanel } from '@/components/autofill/AutofillPreparationPanel'
import * as autofillService from '@/services/autofillService'
import { renderWithRouter } from '@/test/test-utils'

describe('Phase 37 Outbound Polling Worker Frontend UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('displays online outbound worker notice and polls queued worker job to ready state', async () => {
    const user = userEvent.setup()

    vi.spyOn(autofillService, 'getAutofillCapabilities').mockResolvedValue({
      autofill_enabled: true,
      worker_configured: true,
      polling_worker_online: true,
      worker_mode: 'polling',
      browser_automation_available: true,
      manual_preparation_available: true,
      single_application_only: true,
      supported_ats_providers: ['greenhouse', 'lever', 'direct_career'],
      allowed_ats_domains: ['boards.greenhouse.io'],
      active_session: null,
      reason:
        'Local Playwright browser worker is connected via secure outbound polling.',
    })
    vi.spyOn(autofillService, 'listAutofillSessions').mockResolvedValue({
      items: [],
      total: 0,
    })

    vi.spyOn(autofillService, 'applySingleOpportunity').mockResolvedValue({
      session_id: 'sess-poll-1',
      opportunity_id: 'opp-poll-1',
      opportunity_title: 'Backend Intern',
      opportunity_company: 'Acme Cloud',
      target_url: 'https://careers.acme.example/apply',
      portal_provider: 'direct_career',
      session_status: 'data_mapped',
      workflow_stage: 'ready_for_review',
      browser_automation_available: true,
      browser_automation_used: false,
      manual_continue_required: false,
      form_detected: false,
      detected_fields: [],
      field_mappings: [],
      missing_mandatory_fields: [],
      questions: [],
      saved_answers: {},
      linked_application_id: 'app-poll-1',
      linked_application_status: 'saved',
      verification_evidence: [],
      guidance_message:
        'Connected browser worker is opening and inspecting the employer portal...',
      worker_job_id: 'job-poll-1',
      worker_job_status: 'queued',
      worker_mode: 'polling',
      expires_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    })

    const stateSpy = vi
      .spyOn(autofillService, 'getSingleApplicationState')
      .mockResolvedValue({
        session_id: 'sess-poll-1',
        opportunity_id: 'opp-poll-1',
        opportunity_title: 'Backend Intern',
        opportunity_company: 'Acme Cloud',
        target_url: 'https://careers.acme.example/apply',
        portal_provider: 'direct_career',
        session_status: 'fields_populated',
        workflow_stage: 'ready_for_review',
        browser_automation_available: true,
        browser_automation_used: true,
        manual_continue_required: false,
        form_detected: true,
        detected_fields: [],
        field_mappings: [],
        missing_mandatory_fields: [],
        questions: [],
        saved_answers: {},
        execution_summary: {
          total_detected_fields: 4,
          filled_count: 4,
          verified_count: 4,
          skipped_count: 0,
          failed_count: 0,
          resume_attachment_status: 'attached_verified',
          submitted: false,
        },
        resume_attachment: {
          status: 'attached_verified',
          filename: 'cv.pdf',
        },
        linked_application_id: 'app-poll-1',
        linked_application_status: 'saved',
        verification_evidence: [],
        guidance_message:
          'Review the form and press Submit directly on the portal.',
        worker_job_id: 'job-poll-1',
        worker_job_status: 'completed',
        worker_mode: 'polling',
        expires_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      })

    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-poll-1"
        jobUrl="https://careers.acme.example/apply"
        isAuthenticated={true}
      />
    )

    const onlineNotice = await screen.findByTestId('worker-online-notice')
    expect(onlineNotice).toHaveTextContent(/Local Browser Worker Connected/i)

    await user.click(await screen.findByTestId('apply-single-opportunity-btn'))
    const progressBanner = await screen.findByTestId('worker-job-progress-banner')
    expect(progressBanner).toHaveTextContent(/queued/i)

    await waitFor(
      () => {
        expect(stateSpy).toHaveBeenCalledWith('sess-poll-1')
        expect(
          screen.queryByTestId('worker-job-progress-banner')
        ).not.toBeInTheDocument()
      },
      { timeout: 4000 }
    )
    expect(
      screen.getByTestId('single-application-workflow-card')
    ).toHaveTextContent(/Review the form/i)
  })
})
