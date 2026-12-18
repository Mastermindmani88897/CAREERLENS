import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApplicationCard } from '@/components/applications/ApplicationCard'
import { AutofillPreparationPanel } from '@/components/autofill/AutofillPreparationPanel'
import * as applicationService from '@/services/applicationService'
import * as autofillService from '@/services/autofillService'
import { renderWithRouter } from '@/test/test-utils'
import type { ApplicationResponse } from '@/types/application'
import type {
  ApplicationPreparationPacketResponse,
  AutofillCapabilitiesResponse,
} from '@/types/autofill'

const disabledCapabilities: AutofillCapabilitiesResponse = {
  autofill_enabled: false,
  browser_automation_available: false,
  manual_preparation_available: true,
  supported_ats_providers: ['greenhouse', 'lever'],
  allowed_ats_domains: ['boards.greenhouse.io', 'jobs.lever.co'],
  reason:
    'Automated headless browser inspection and form submission are disabled in this deployment (512 MB memory limit).',
}

const samplePacket: ApplicationPreparationPacketResponse = {
  session_id: 'sess-p34-1',
  opportunity_id: 'opp-p34-1',
  opportunity_title: 'Backend Python Engineer',
  opportunity_company: 'CloudScale',
  status: 'data_mapped',
  ats_provider: 'unsupported',
  ats_supported: false,
  browser_automation_available: false,
  manual_continue_required: true,
  guidance_message:
    'Browser automation is disabled in this deployment. Prepare your packet and apply manually.',
  target_url: 'https://remotive.com/remote-jobs/backend-python-123',
  normalized_payload: {
    contact: {
      full_name: 'Jordan Dev',
      email: 'jordan@example.com',
      phone: '',
      location_full: 'Bengaluru, India',
    },
  },
  missing_fields: ['contact.phone', 'resume'],
  missing_mandatory_fields: [
    {
      field_key: 'contact.phone',
      label: 'Phone Number',
      category: 'contact',
      required: true,
      hint: 'Add your phone number in Profile or provide it in missing info below.',
    },
  ],
  saved_answers: {},
  preparation_notes: null,
  resume_id: null,
  resume_filename: null,
  linked_application_id: 'app-p34-1',
  linked_application_status: 'saved',
  expires_at: '2026-12-31T23:59:59Z',
  created_at: '2026-12-18T10:00:00Z',
  updated_at: '2026-12-18T10:00:00Z',
}

describe('Phase 34 Application Workflow Completion UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    localStorage.setItem('access_token', 'valid.jwt.token')
  })

  afterEach(() => {
    localStorage.clear()
  })

  it('shows browser availability notice, prepares packet, saves missing answers, and notifies tracking', async () => {
    vi.spyOn(autofillService, 'getAutofillCapabilities').mockResolvedValue(
      disabledCapabilities
    )
    vi.spyOn(autofillService, 'listAutofillSessions').mockResolvedValue({
      items: [],
      total: 0,
    })
    const prepSpy = vi
      .spyOn(autofillService, 'prepareApplicationPacket')
      .mockResolvedValue(samplePacket)
    const saveSpy = vi
      .spyOn(autofillService, 'savePreparationAnswers')
      .mockResolvedValue({
        ...samplePacket,
        status: 'candidate_review',
        missing_mandatory_fields: [],
        saved_answers: {
          'contact.phone': '+1-555-0199',
          'custom.work_authorization': 'Authorized',
        },
        preparation_notes: 'Submitted via portal',
      })
    const onAppUpdated = vi.fn()

    const user = userEvent.setup()
    renderWithRouter(
      <AutofillPreparationPanel
        opportunityId="opp-p34-1"
        jobUrl="https://remotive.com/remote-jobs/backend-python-123"
        isAuthenticated={true}
        onApplicationUpdated={onAppUpdated}
      />
    )

    await waitFor(() => {
      expect(
        screen.getByTestId('autofill-capabilities-notice')
      ).toBeInTheDocument()
    })
    expect(screen.getByText(/512 MB memory limit/i)).toBeInTheDocument()
    expect(screen.queryByTestId('prepare-autofill-btn')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('prepare-application-packet-btn'))
    await waitFor(() => {
      expect(screen.getByTestId('application-packet-card')).toBeInTheDocument()
    })
    expect(prepSpy).toHaveBeenCalledWith('opp-p34-1', {
      saveApplicationDraft: true,
    })
    expect(onAppUpdated).toHaveBeenCalledTimes(1)
    expect(screen.getByText(/Draft Saved — Not Submitted/i)).toBeInTheDocument()
    expect(screen.getByTestId('packet-missing-fields')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Phone Number'), '+1-555-0199')
    await user.type(
      screen.getByLabelText(/Work Authorization \/ Availability/i),
      'Authorized'
    )
    await user.click(screen.getByTestId('save-prep-answers-btn'))

    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalled()
    })
    expect(screen.getByTestId('packet-saved-status')).toHaveTextContent(
      /not submitted/i
    )
  })

  it('loads status history timeline lazily in ApplicationCard when not preloaded in list API', async () => {
    const appWithoutHistory: ApplicationResponse = {
      id: 'app-hist-1',
      candidate_profile_id: 'cand-1',
      opportunity_id: 'opp-1',
      status: 'applied',
      applied_date: '2026-12-18',
      notes: 'Verified submission',
      created_at: '2026-12-18T08:00:00Z',
      updated_at: '2026-12-18T09:00:00Z',
      opportunity: {
        id: 'opp-1',
        title: 'Backend Engineer',
        company: 'CloudScale',
        location_city: 'Remote',
        location_state: null,
        location_country: null,
        work_mode: 'remote',
        employment_type: 'fulltime',
        salary_min: null,
        salary_max: null,
        salary_currency: null,
        is_active: true,
      },
    }

    const detailSpy = vi
      .spyOn(applicationService, 'getApplicationById')
      .mockResolvedValue({
        ...appWithoutHistory,
        status_history: [
          {
            id: 'h-1',
            application_id: 'app-hist-1',
            status: 'saved',
            changed_at: '2026-12-18T08:00:00Z',
            notes: 'Prepared draft',
          },
          {
            id: 'h-2',
            application_id: 'app-hist-1',
            status: 'applied',
            changed_at: '2026-12-18T09:00:00Z',
            notes: 'Verified external application',
          },
        ],
      })

    const user = userEvent.setup()
    renderWithRouter(
      <ApplicationCard
        application={appWithoutHistory}
        onUpdateStatus={vi.fn()}
      />
    )

    const histBtn = screen.getByRole('button', { name: /View History/i })
    await user.click(histBtn)

    await waitFor(() => {
      expect(detailSpy).toHaveBeenCalledWith('app-hist-1')
      expect(screen.getByText('Prepared draft')).toBeInTheDocument()
      expect(screen.getByText('Verified external application')).toBeInTheDocument()
    })
  })
})
