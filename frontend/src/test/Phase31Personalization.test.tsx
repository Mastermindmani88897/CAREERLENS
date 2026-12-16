import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PersonalizationProvider } from '@/contexts/PersonalizationContext'
import { DashboardPage } from '@/pages/DashboardPage'
import { ProfilePage } from '@/pages/ProfilePage'
import { RecommendationsPage } from '@/pages/RecommendationsPage'
import { ResumePage } from '@/pages/ResumePage'
import * as applicationService from '@/services/applicationService'
import * as matchingService from '@/services/matchingService'
import * as profileService from '@/services/profileService'
import * as recommendationService from '@/services/recommendationService'
import * as resumeService from '@/services/resumeService'
import type { ProfileDetailResponse, ProfileSyncResult } from '@/types/profile'
import type { RecommendationListResponse } from '@/types/recommendation'
import type { ResumeResponse } from '@/types/resume'

const mockProfile: ProfileDetailResponse = {
  id: 'prof-31',
  user_id: 'user-31',
  full_name: 'Jordan Lee',
  headline: 'Backend Engineer',
  summary: 'Python and FastAPI systems engineer',
  preferred_work_mode: 'remote',
  preferred_employment_type: 'fulltime',
  open_to_relocation: false,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-16T12:00:00Z',
  skills: [
    {
      id: 'sk-1',
      candidate_profile_id: 'prof-31',
      skill_name: 'Python',
      category: 'technical',
      source: 'resume',
      created_at: '2026-12-16T12:00:00Z',
    },
  ],
  educations: [],
  experiences: [],
  projects: [],
  certifications: [],
}

const mockResumeA: ResumeResponse = {
  id: 'res-a',
  candidate_profile_id: 'prof-31',
  filename: 'python_backend_cv.txt',
  file_type: 'txt',
  status: 'parsed',
  created_at: '2026-12-16T12:00:00Z',
  parsed_data: {
    status: 'parsed',
    contact: { full_name: 'Jordan Lee', email: 'jordan@example.com' },
    skills: [{ skill: 'Python', category: 'backend', source_section: 'skills', evidence: 'Python' }],
    education: [],
    experience: [],
    projects: [],
    certifications: [],
    sections: {},
    raw_character_count: 200,
    normalized_character_count: 190,
    extracted_at: '2026-12-16T12:00:00Z',
  },
}

const mockResumeB: ResumeResponse = {
  ...mockResumeA,
  id: 'res-b',
  filename: 'react_frontend_cv.txt',
  parsed_data: {
    ...mockResumeA.parsed_data!,
    skills: [{ skill: 'React', category: 'frontend', source_section: 'skills', evidence: 'React' }],
  },
}

const pythonRecommendations: RecommendationListResponse = {
  items: [
    {
      id: 'opp-py',
      title: 'Senior Python FastAPI Engineer',
      company: 'CloudScale',
      description: 'Build Python APIs.',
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
      posted_date: '2026-12-16',
      required_skills: ['Python', 'FastAPI'],
      preferred_skills: [],
      is_active: true,
      created_at: '2026-12-16T00:00:00Z',
      updated_at: '2026-12-16T00:00:00Z',
      semantic_similarity: 0.72,
      match_score: 0.81,
      eligibility_status: 'eligible',
      matched_skills: ['python', 'fastapi'],
      missing_skills: [],
      match_reasons: ['Strong skill alignment (2 required skills matched)'],
      skill_gap_summary: 'All 2 required skills matched.',
    },
  ],
  total: 1,
  page: 1,
  page_size: 12,
  total_pages: 1,
}

const reactRecommendations: RecommendationListResponse = {
  items: [
    {
      ...pythonRecommendations.items[0],
      id: 'opp-react',
      title: 'Staff React TypeScript Engineer',
      company: 'PixelCraft',
      required_skills: ['React', 'TypeScript'],
      matched_skills: ['react', 'typescript'],
      match_reasons: ['Strong skill alignment (2 required skills matched)'],
    },
  ],
  total: 1,
  page: 1,
  page_size: 12,
  total_pages: 1,
}

describe('Phase 31 Automatic Resume-Driven Personalization Frontend', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    localStorage.setItem('access_token', 'valid.jwt.token')
  })

  afterEach(() => {
    localStorage.clear()
  })

  it('auto-syncs uploaded resume, updates personalization, and switches results cleanly for Resume B', async () => {
    vi.spyOn(resumeService, 'listResumes').mockResolvedValue({ items: [], total: 0 })
    const uploadSpy = vi
      .spyOn(resumeService, 'uploadResume')
      .mockResolvedValueOnce(mockResumeA)
      .mockResolvedValueOnce(mockResumeB)

    const syncResultA: ProfileSyncResult = {
      profile_id: 'prof-31',
      resume_id: 'res-a',
      fields_updated: [],
      skills_added: 1,
      educations_added: 0,
      experiences_added: 0,
      projects_added: 0,
      certifications_added: 0,
      preserved_fields: [],
      message: 'Synced Python resume.',
      personalization_status: 'completed',
      evaluated_matches_count: 5,
      recommended_opportunities_count: 1,
    }
    const syncResultB: ProfileSyncResult = {
      ...syncResultA,
      resume_id: 'res-b',
      message: 'Synced React resume.',
    }

    const syncSpy = vi
      .spyOn(profileService, 'syncProfileFromResume')
      .mockResolvedValueOnce(syncResultA)
      .mockResolvedValueOnce(syncResultB)
    vi.spyOn(profileService, 'getMyProfile').mockResolvedValue(mockProfile)
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 5,
      page: 1,
      page_size: 100,
      total_pages: 1,
    })
    vi.spyOn(recommendationService, 'getRecommendations')
      .mockResolvedValueOnce(pythonRecommendations)
      .mockResolvedValueOnce(reactRecommendations)

    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <ResumePage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    // Upload Resume A -> automatically syncs & displays Python recommendation
    const fileInput = screen.getByTestId('resume-file-input')
    fireEvent.change(fileInput, {
      target: { files: [new File(['python cv'], 'python_backend_cv.txt', { type: 'text/plain' })] },
    })
    fireEvent.click(screen.getByTestId('upload-submit-button'))

    expect(await screen.findByTestId('resume-personalization-ready')).toBeInTheDocument()
    expect(syncSpy).toHaveBeenCalledWith('res-a')
    expect(screen.getByText(/Senior Python FastAPI Engineer/i)).toBeInTheDocument()

    // Upload Resume B -> automatically re-syncs & replaces with React recommendation
    fireEvent.change(screen.getByTestId('resume-file-input'), {
      target: { files: [new File(['react cv'], 'react_frontend_cv.txt', { type: 'text/plain' })] },
    })
    fireEvent.click(screen.getByTestId('upload-submit-button'))

    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledTimes(2)
      expect(syncSpy).toHaveBeenCalledWith('res-b')
    })
    expect(await screen.findByText(/Staff React TypeScript Engineer/i)).toBeInTheDocument()
  })

  it('shows failure state and retries personalization when background matching fails', async () => {
    vi.spyOn(resumeService, 'listResumes').mockResolvedValue({
      items: [mockResumeA],
      total: 1,
    })
    vi.spyOn(profileService, 'syncProfileFromResume').mockResolvedValueOnce({
      profile_id: 'prof-31',
      resume_id: 'res-a',
      fields_updated: [],
      skills_added: 1,
      educations_added: 0,
      experiences_added: 0,
      projects_added: 0,
      certifications_added: 0,
      preserved_fields: [],
      message: 'Synced resume.',
      personalization_status: 'failed',
    })
    const retrySpy = vi
      .spyOn(profileService, 'triggerPersonalization')
      .mockResolvedValueOnce({
        profile_id: 'prof-31',
        status: 'completed',
        evaluated_matches_count: 3,
        recommended_opportunities_count: 1,
      })
    vi.spyOn(profileService, 'getMyProfile').mockResolvedValue(mockProfile)
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 3,
      page: 1,
      page_size: 100,
      total_pages: 1,
    })
    vi.spyOn(recommendationService, 'getRecommendations').mockResolvedValue(
      pythonRecommendations
    )

    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <ResumePage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    expect(await screen.findByTestId('resume-page-sync-btn')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('resume-page-sync-btn'))

    expect(await screen.findByTestId('resume-personalization-error')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Retry Matching/i }))

    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(true, 'valid.jwt.token')
    })
    expect(await screen.findByTestId('resume-personalization-ready')).toBeInTheDocument()
  })

  it('auto-refreshes RecommendationsPage when ProfilePage adds a skill and renders all 6 DashboardPage metrics', async () => {
    vi.spyOn(profileService, 'getMyProfile').mockResolvedValue(mockProfile)
    vi.spyOn(resumeService, 'listResumes').mockResolvedValue({ items: [], total: 0 })
    let skillAdded = false
    vi.spyOn(profileService, 'addSkill').mockImplementation(async () => {
      skillAdded = true
      return {
        id: 'sk-2',
        candidate_profile_id: 'prof-31',
        skill_name: 'React',
        category: 'technical',
        source: 'manual',
        created_at: '2026-12-16T12:05:00Z',
      }
    })
    vi.spyOn(profileService, 'getPersonalizationStatus').mockResolvedValue({
      profile_id: 'prof-31',
      status: 'completed',
      evaluated_matches_count: 4,
      recommended_opportunities_count: 1,
    })
    const getRecsSpy = vi
      .spyOn(recommendationService, 'getRecommendations')
      .mockImplementation(async () =>
        skillAdded ? reactRecommendations : pythonRecommendations
      )
    vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
      items: [],
      total: 4,
      page: 1,
      page_size: 100,
      total_pages: 1,
    })
    vi.spyOn(applicationService, 'listApplications').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 50,
      total_pages: 0,
    })

    render(
      <MemoryRouter>
        <PersonalizationProvider>
          <ProfilePage />
          <RecommendationsPage />
          <DashboardPage />
        </PersonalizationProvider>
      </MemoryRouter>
    )

    // Verify all 6 dashboard stat cards are displayed
    expect(await screen.findByTestId('stat-recommended-matches')).toBeInTheDocument()
    expect(screen.getByTestId('stat-evaluated-matches')).toBeInTheDocument()
    expect(screen.getByTestId('stat-saved-opportunities')).toBeInTheDocument()
    expect(screen.getByTestId('stat-active-applications')).toBeInTheDocument()
    expect(screen.getByTestId('stat-interview-pipeline')).toBeInTheDocument()
    expect(screen.getByTestId('stat-offers-received')).toBeInTheDocument()

    // Wait for initial recommendations render
    expect(await screen.findByText('Senior Python FastAPI Engineer')).toBeInTheDocument()

    // Add a skill on ProfilePage -> triggers personalization -> RecommendationsPage updates automatically
    fireEvent.click(screen.getByTestId('toggle-add-skill-btn'))
    fireEvent.change(screen.getByLabelText(/Skill Name/i), {
      target: { value: 'React' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Save Skill/i }))

    expect(
      await screen.findByTestId('recommendations-personalization-updated')
    ).toBeInTheDocument()
    expect(await screen.findByText('Staff React TypeScript Engineer')).toBeInTheDocument()
    expect(getRecsSpy.mock.calls.length).toBeGreaterThanOrEqual(2)
  })
})
