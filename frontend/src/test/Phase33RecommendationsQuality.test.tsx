import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PersonalizationProvider, usePersonalization } from '@/contexts/PersonalizationContext'
import { RecommendationsPage } from '@/pages/RecommendationsPage'
import * as matchingService from '@/services/matchingService'
import * as profileService from '@/services/profileService'
import * as recommendationService from '@/services/recommendationService'
import { RecommendationError } from '@/services/recommendationService'
import type { ProfileDetailResponse } from '@/types/profile'
import type { RecommendationListResponse } from '@/types/recommendation'

const baseProfile: ProfileDetailResponse = {
  id: 'prof-33',
  user_id: 'user-33',
  full_name: 'Jordan Dev',
  headline: 'Software Engineer',
  summary: 'Backend systems developer',
  preferred_work_mode: 'remote',
  preferred_employment_type: 'fulltime',
  open_to_relocation: false,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-18T10:00:00Z',
  skills: [],
  educations: [],
  experiences: [],
  projects: [],
  certifications: [],
}

const recsWithDetails: RecommendationListResponse = {
  items: [
    {
      id: 'opp-py-1',
      title: 'Backend Python Engineer',
      company: 'CloudScale',
      description: 'Build FastAPI APIs and Docker services.',
      opportunity_type: 'job',
      employment_type: 'fulltime',
      work_mode: 'remote',
      required_education_level: 'bachelor',
      location_city: 'Remote',
      location_state: null,
      location_country: null,
      salary_min: null,
      salary_max: null,
      salary_currency: null,
      min_experience_years: null,
      max_experience_years: null,
      application_deadline: null,
      job_url: 'https://example.com/py',
      source: 'api',
      source_id: 'py-1',
      posted_date: '2026-12-18',
      required_skills: ['Python', 'FastAPI', 'Kubernetes'],
      preferred_skills: [],
      is_active: true,
      created_at: '2026-12-18T00:00:00Z',
      updated_at: '2026-12-18T00:00:00Z',
      semantic_similarity: 0.64,
      match_score: 0.84,
      eligibility_status: 'eligible',
      matched_skills: ['python', 'fastapi'],
      missing_skills: ['kubernetes'],
      partially_matching_skills: ['kubernetes (related candidate skill: docker)'],
      match_reasons: ['Strong skill alignment (2 required skills matched)'],
      skill_gap_summary: 'Matched 2 of 3 required skills.',
    },
  ],
  total: 1,
  page: 1,
  page_size: 12,
  total_pages: 1,
}

const updatedReactRecs: RecommendationListResponse = {
  ...recsWithDetails,
  items: [
    {
      ...recsWithDetails.items[0],
      id: 'opp-react-1',
      title: 'Frontend React Engineer',
      company: 'PixelLabs',
      required_skills: ['React', 'TypeScript'],
      match_score: 0.89,
      matched_skills: ['react', 'typescript'],
      missing_skills: [],
      partially_matching_skills: [],
      match_reasons: ['Strong skill alignment (2 required skills matched)'],
    },
  ],
}

function ProfileUpdateTrigger() {
  const { notifyProfileMutated } = usePersonalization()
  return (
    <button
      type="button"
      onClick={() => void notifyProfileMutated({ relevant: true })}
    >
      Trigger Profile Skill Update
    </button>
  )
}

describe('Phase 33 Frontend Recommendation Quality & Interaction', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    localStorage.setItem('access_token', 'valid.jwt.token')
  })

  afterEach(() => {
    localStorage.clear()
  })

  it('displays match percentages, matched/related/gap skills, and switches categories cleanly', async () => {
    const recSpy = vi
      .spyOn(recommendationService, 'getRecommendations')
      .mockResolvedValue(recsWithDetails)
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 100,
      total_pages: 0,
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <RecommendationsPage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Backend Python Engineer')).toBeInTheDocument()
    })
    expect(screen.getByText('84% Match')).toBeInTheDocument()
    expect(screen.getByText('Matched:')).toBeInTheDocument()
    expect(screen.getByText('Related:')).toBeInTheDocument()
    expect(screen.getByText('kubernetes (related candidate skill: docker)')).toBeInTheDocument()
    expect(screen.getByText('Gaps:')).toBeInTheDocument()

    // Click Coding Contests pill filter
    await user.click(screen.getByRole('button', { name: 'Coding Contests' }))
    await waitFor(() => {
      expect(recSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({ opportunity_type: 'coding_contest', page: 1 })
      )
    })
  })

  it('renders empty filter reset and 500 error recovery cleanly', async () => {
    const recSpy = vi
      .spyOn(recommendationService, 'getRecommendations')
      .mockRejectedValueOnce(new RecommendationError('Server unavailable', 500))
      .mockResolvedValueOnce({
        items: [],
        total: 0,
        page: 1,
        page_size: 12,
        total_pages: 0,
      })
      .mockResolvedValueOnce(recsWithDetails)
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 100,
      total_pages: 0,
    })

    const user = userEvent.setup()
    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <RecommendationsPage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Unable to load recommendations')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Try Again/i }))

    await waitFor(() => {
      expect(screen.getByText('No recommendations match your filters')).toBeInTheDocument()
    })
    await user.click(screen.getByRole('button', { name: /Reset All Filters/i }))
    await waitFor(() => {
      expect(screen.getByText('Backend Python Engineer')).toBeInTheDocument()
    })
    expect(recSpy).toHaveBeenCalledTimes(3)
  })

  it('refreshes recommendations automatically on profile mutation without duplicate filter calls', async () => {
    vi.spyOn(profileService, 'getPersonalizationStatus').mockResolvedValue({
      profile_id: 'prof-33',
      status: 'completed',
      evaluated_matches_count: 1,
      recommended_opportunities_count: 1,
      profile_updated_at: '2026-12-18T11:00:00Z',
    })
    vi.spyOn(profileService, 'getMyProfile').mockResolvedValue(baseProfile)
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 100,
      total_pages: 0,
    })

    const recSpy = vi
      .spyOn(recommendationService, 'getRecommendations')
      .mockResolvedValueOnce(recsWithDetails)
      .mockResolvedValue(updatedReactRecs)

    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <ProfileUpdateTrigger />
          <RecommendationsPage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Backend Python Engineer')).toBeInTheDocument()
    })
    const callsBeforeMutation = recSpy.mock.calls.length

    fireEvent.click(screen.getByRole('button', { name: 'Trigger Profile Skill Update' }))

    await waitFor(() => {
      expect(screen.getByText('Frontend React Engineer')).toBeInTheDocument()
    })
    expect(screen.getByText('89% Match')).toBeInTheDocument()

    // Wait for RecommendationsPage version-triggered refresh to settle
    await waitFor(() => {
      expect(screen.getByTestId('recommendations-personalization-updated')).toBeInTheDocument()
    })
    const callsAfterMutation = recSpy.mock.calls.length
    expect(callsAfterMutation).toBeGreaterThan(callsBeforeMutation)

    // Subsequent filter click must trigger only ONE additional debounced fetch (not two)
    fireEvent.click(screen.getByRole('button', { name: 'Hackathons' }))
    await waitFor(() => {
      expect(recSpy).toHaveBeenCalledTimes(callsAfterMutation + 1)
    })
    await new Promise((r) => setTimeout(r, 400))
    expect(recSpy).toHaveBeenCalledTimes(callsAfterMutation + 1)
  })
})
