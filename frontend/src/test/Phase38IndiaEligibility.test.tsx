/**
 * Phase 38 Frontend Tests:
 * - IndiaEligibilityBadge rendering (India Eligible, India Remote, Eligibility Unverified, Not Eligible in India)
 * - OpportunityFilters and RecommendationFilters India eligibility selector
 * - OpportunitiesPage & OpportunityDetailPage related India-eligible opportunities
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { IndiaEligibilityBadge } from '@/components/opportunities/IndiaEligibilityBadge'
import { OpportunityCard } from '@/components/opportunities/OpportunityCard'
import { OpportunityFilters } from '@/components/opportunities/OpportunityFilters'
import { RecommendationFilters } from '@/components/recommendations/RecommendationFilters'
import { PersonalizationProvider } from '@/contexts/PersonalizationContext'
import { OpportunitiesPage } from '@/pages/OpportunitiesPage'
import { OpportunityDetailPage } from '@/pages/OpportunityDetailPage'
import * as applicationService from '@/services/applicationService'
import * as matchingService from '@/services/matchingService'
import * as opportunityService from '@/services/opportunityService'
import type { Opportunity, OpportunityDetail } from '@/types/opportunity'

function makeOpportunity(overrides: Partial<Opportunity> = {}): Opportunity {
  return {
    id: 'opp-india-1',
    title: 'Backend Python Engineer',
    company: 'Razorpay Tech',
    description: 'Build Python APIs in Bengaluru.',
    opportunity_type: 'job',
    employment_type: 'fulltime',
    work_mode: 'hybrid',
    required_education_level: 'bachelor',
    location_city: 'Bengaluru',
    location_state: 'Karnataka',
    location_country: 'India',
    eligible_countries: ['IN'],
    excluded_countries: [],
    work_location: 'Bengaluru, Karnataka, India',
    remote_scope: 'onsite_or_hybrid',
    india_eligible: true,
    india_eligibility_status: 'india_eligible_verified',
    eligibility_evidence: 'Explicit India location/eligibility detected.',
    eligibility_source: 'location_country',
    salary_min: 1800000,
    salary_max: 2600000,
    salary_currency: 'INR',
    min_experience_years: 2,
    max_experience_years: 5,
    application_deadline: '2027-01-31',
    job_url: 'https://careers.example.com/jobs/1',
    source: 'manual',
    source_id: 'in-1',
    posted_date: '2026-12-10',
    required_skills: ['Python', 'FastAPI'],
    preferred_skills: ['PostgreSQL'],
    is_active: true,
    created_at: '2026-12-10T00:00:00Z',
    updated_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

describe('Phase 38 India Eligibility UI & Filtering', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('renders clear distinct badges for India Eligible, India Remote, Unverified, and Ineligible', () => {
    const { rerender } = render(
      <IndiaEligibilityBadge
        status="india_eligible_verified"
        workMode="onsite"
        remoteScope="onsite_or_hybrid"
      />
    )
    expect(screen.getByText('India Eligible')).toBeInTheDocument()

    rerender(
      <IndiaEligibilityBadge
        status="india_eligible_verified"
        workMode="remote"
        remoteScope="global"
      />
    )
    expect(screen.getByText('India Remote')).toBeInTheDocument()

    rerender(<IndiaEligibilityBadge status="eligibility_unknown" workMode="remote" />)
    expect(screen.getByText('Eligibility Unverified')).toBeInTheDocument()

    rerender(<IndiaEligibilityBadge status="india_ineligible_verified" workMode="remote" />)
    expect(screen.getByText('Not Eligible in India')).toBeInTheDocument()
  })

  it('renders India eligibility badge on OpportunityCard', () => {
    const opp = makeOpportunity({
      work_mode: 'remote',
      remote_scope: 'india',
      location_city: null,
      location_state: null,
      location_country: 'India',
      work_location: 'Remote (India)',
    })

    render(
      <MemoryRouter>
        <OpportunityCard opportunity={opp} />
      </MemoryRouter>
    )

    expect(screen.getByText('India Remote')).toBeInTheDocument()
    expect(screen.getByText('India')).toBeInTheDocument()
  })

  it('triggers eligibility_scope change on OpportunityFilters and RecommendationFilters', () => {
    const onOppFilterChange = vi.fn()
    render(
      <OpportunityFilters
        filters={{ eligibility_scope: 'india_eligible_only' }}
        onFilterChange={onOppFilterChange}
        onReset={vi.fn()}
        totalCount={5}
      />
    )

    const oppSelect = screen.getByLabelText('India Eligibility')
    fireEvent.change(oppSelect, { target: { value: 'include_unverified' } })
    expect(onOppFilterChange).toHaveBeenCalledWith({
      eligibility_scope: 'include_unverified',
      page: 1,
    })

    const onRecFilterChange = vi.fn()
    render(
      <RecommendationFilters
        filters={{ eligibility_scope: 'india_eligible_only' }}
        onFilterChange={onRecFilterChange}
        onReset={vi.fn()}
        totalCount={4}
      />
    )

    const selects = screen.getAllByLabelText('India Eligibility')
    fireEvent.change(selects[1], { target: { value: 'unverified_only' } })
    expect(onRecFilterChange).toHaveBeenCalledWith({
      eligibility_scope: 'unverified_only',
      page: 1,
    })
  })

  it('passes verified India-eligible default filter in OpportunitiesPage', async () => {
    const getOppsSpy = vi.spyOn(opportunityService, 'getOpportunities').mockResolvedValue({
      items: [makeOpportunity()],
      total: 1,
      page: 1,
      page_size: 12,
      total_pages: 1,
    })

    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <OpportunitiesPage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(getOppsSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          eligibility_scope: 'india_eligible_only',
        })
      )
    })
    expect(await screen.findByText('India Eligible')).toBeInTheDocument()
  })

  it('displays ineligible notice and related India-eligible opportunities on OpportunityDetailPage', async () => {
    const detailOpp: OpportunityDetail = {
      ...makeOpportunity({
        id: 'opp-us-only',
        title: 'US Federal Engineer',
        company: 'US Agency',
        location_city: 'Washington',
        location_state: 'DC',
        location_country: 'United States',
        india_eligible: false,
        india_eligibility_status: 'india_ineligible_verified',
        eligible_countries: ['US'],
        work_location: 'Washington, DC, United States',
        eligibility_evidence: 'USAJOBS federal government role restricted to United States.',
        eligibility_source: 'usajobs.federal_country',
      }),
      skills: [],
    }
    const relatedIndiaOpp = makeOpportunity({
      id: 'opp-rel-1',
      title: 'Related India Backend Engineer',
      company: 'Swiggy Engineering',
      work_mode: 'remote',
      remote_scope: 'india',
    })

    vi.spyOn(opportunityService, 'getOpportunityById').mockResolvedValue(detailOpp)
    vi.spyOn(opportunityService, 'getRelatedOpportunities').mockResolvedValue([relatedIndiaOpp])
    vi.spyOn(matchingService, 'getMatchByOpportunityId').mockRejectedValue(new Error('not auth'))
    vi.spyOn(applicationService, 'listApplications').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 100,
      total_pages: 0,
    })

    render(
      <MemoryRouter initialEntries={['/opportunities/opp-us-only']}>
        <Routes>
          <Route path="/opportunities/:id" element={<OpportunityDetailPage />} />
        </Routes>
      </MemoryRouter>
    )

    expect(
      await screen.findByText('Not Eligible for Candidates Residing in India')
    ).toBeInTheDocument()
    expect(
      await screen.findByText('Related India-Eligible Opportunities')
    ).toBeInTheDocument()
    expect(await screen.findByText('Related India Backend Engineer')).toBeInTheDocument()
  })
})
