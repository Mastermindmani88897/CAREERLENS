import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SkillGapCard } from '@/components/matching/SkillGapCard'
import { OpportunityFilters } from '@/components/opportunities/OpportunityFilters'
import { RecommendationFilters } from '@/components/recommendations/RecommendationFilters'
import { OpportunitiesPage } from '@/pages/OpportunitiesPage'
import { renderWithRouter } from '@/test/test-utils'

describe('Phase 29 Skill-Gap Display and Discovery Sync', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('renders partially matching skills, learning priorities, and summary in SkillGapCard', () => {
    renderWithRouter(
      <SkillGapCard
        skillGap={{
          matched_required_skills: ['react'],
          missing_required_skills: ['javascript', 'docker'],
          matched_preferred_skills: [],
          missing_preferred_skills: ['kubernetes'],
          partially_matching_skills: ['javascript (related candidate skill: typescript)'],
          recommended_learning_priorities: [
            'High priority (required): docker',
            'Medium priority (required, bridge from related skill): javascript',
          ],
          skill_gap_summary: 'Matched 1 of 3 required skills; focus first on docker, javascript.',
        }}
      />
    )

    expect(
      screen.getByText(/Matched 1 of 3 required skills; focus first on docker, javascript\./i)
    ).toBeInTheDocument()
    expect(screen.getByText(/Partially Matching Related Skills/i)).toBeInTheDocument()
    expect(screen.getByText(/javascript \(related candidate skill: typescript\)/i)).toBeInTheDocument()
    expect(screen.getByText(/Recommended Learning Priorities/i)).toBeInTheDocument()
    expect(screen.getByText(/High priority \(required\): docker/i)).toBeInTheDocument()
  })

  it('renders Coding Contests filter in OpportunityFilters and RecommendationFilters', () => {
    const onOppFilter = vi.fn()
    renderWithRouter(
      <OpportunityFilters
        filters={{ page: 1, page_size: 12, opportunity_type: '' }}
        onFilterChange={onOppFilter}
        onReset={vi.fn()}
        totalCount={0}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: /Coding Contests/i }))
    expect(onOppFilter).toHaveBeenCalledWith({ opportunity_type: 'coding_contest', page: 1 })

    const onRecFilter = vi.fn()
    renderWithRouter(
      <RecommendationFilters
        filters={{ page: 1, page_size: 12, opportunity_type: '' }}
        onFilterChange={onRecFilter}
        onReset={vi.fn()}
        totalCount={0}
      />
    )
    const contestButtons = screen.getAllByRole('button', { name: /Coding Contests/i })
    fireEvent.click(contestButtons[1])
    expect(onRecFilter).toHaveBeenCalledWith({ opportunity_type: 'coding_contest', page: 1 })
  })

  it('triggers live connector sync when authenticated user clicks Sync Live Opportunities', async () => {
    localStorage.setItem('access_token', 'jwt.test.token')

    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.includes('/api/v1/opportunities/sync') && init?.method === 'POST') {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            synced_sources: ['remotive', 'arbeitnow', 'techsnap_hackathons'],
            created: 14,
            skipped: 2,
            errors: 0,
          }),
        })
      }
      return Promise.resolve({
        ok: true,
        json: async () => ({
          items: [],
          total: 0,
          page: 1,
          page_size: 12,
          total_pages: 0,
        }),
      })
    })
    vi.stubGlobal('fetch', fetchMock)

    renderWithRouter(<OpportunitiesPage />)

    const syncBtn = await screen.findByRole('button', { name: /Sync Live Opportunities/i })
    await waitFor(() => expect(syncBtn).toBeEnabled())
    fireEvent.click(syncBtn)

    await waitFor(() => {
      expect(
        screen.getByText(/Synced 3 sources \(14 new, 2 existing\)\./i)
      ).toBeInTheDocument()
    })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/opportunities/sync?force=true',
      expect.objectContaining({ method: 'POST' })
    )
  })
})
