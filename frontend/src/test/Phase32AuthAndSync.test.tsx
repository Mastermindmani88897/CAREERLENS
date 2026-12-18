import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthProvider } from '@/contexts/AuthContext'
import { PersonalizationProvider } from '@/contexts/PersonalizationContext'
import { LoginPage } from '@/pages/LoginPage'
import { OpportunitiesPage } from '@/pages/OpportunitiesPage'
import { RegisterPage } from '@/pages/RegisterPage'
import { ResumePage } from '@/pages/ResumePage'
import * as authService from '@/services/authService'
import * as matchingService from '@/services/matchingService'
import * as opportunityService from '@/services/opportunityService'
import * as profileService from '@/services/profileService'
import * as recommendationService from '@/services/recommendationService'
import * as resumeService from '@/services/resumeService'
import type { ProfileDetailResponse, ProfileSyncResult } from '@/types/profile'
import type { ResumeResponse } from '@/types/resume'

describe('Phase 32 Password Visibility & Resume Replacement UI', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  afterEach(() => {
    localStorage.clear()
  })

  describe('Password visibility toggle on LoginPage and RegisterPage', () => {
    it('hides password by default, toggles show/hide without altering value or submitting form, and submits cleanly', async () => {
      const loginSpy = vi.spyOn(authService, 'loginUser').mockResolvedValueOnce({
        access_token: 'jwt.token',
        token_type: 'bearer',
      })
      vi.spyOn(authService, 'getCurrentUser').mockResolvedValueOnce({
        id: 'u-32',
        email: 'user@careerlens.dev',
        is_active: true,
        is_admin: false,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      })

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/login']}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/dashboard" element={<div>Dashboard</div>} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      const passwordInput = screen.getByLabelText(/Password/i) as HTMLInputElement
      expect(passwordInput.type).toBe('password')

      await user.type(screen.getByLabelText(/Email Address/i), 'user@careerlens.dev')
      await user.type(passwordInput, 'MySecret!123')
      expect(passwordInput.value).toBe('MySecret!123')

      // Click show password toggle -> exposes text, does NOT submit form, keeps exact value
      const showBtn = screen.getByRole('button', { name: 'Show password' })
      expect(showBtn).toHaveAttribute('aria-pressed', 'false')
      await user.click(showBtn)

      expect(passwordInput.type).toBe('text')
      expect(passwordInput.value).toBe('MySecret!123')
      expect(loginSpy).not.toHaveBeenCalled()

      // Toggle back to hidden -> hides text again
      const hideBtn = screen.getByRole('button', { name: 'Hide password' })
      expect(hideBtn).toHaveAttribute('aria-pressed', 'true')
      await user.click(hideBtn)

      expect(passwordInput.type).toBe('password')
      expect(passwordInput.value).toBe('MySecret!123')

      // Submit form cleanly
      await user.click(screen.getByRole('button', { name: /Sign In/i }))
      await waitFor(() => {
        expect(loginSpy).toHaveBeenCalledWith({
          email: 'user@careerlens.dev',
          password: 'MySecret!123',
        })
      })
    })

    it('supports independent show/hide toggles for password and confirm password on RegisterPage', async () => {
      const regSpy = vi.spyOn(authService, 'registerUser').mockResolvedValueOnce({
        id: 'u-32',
        email: 'new@careerlens.dev',
        is_active: true,
        is_admin: false,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      })
      vi.spyOn(authService, 'loginUser').mockResolvedValueOnce({
        access_token: 'jwt.token',
        token_type: 'bearer',
      })
      vi.spyOn(authService, 'getCurrentUser').mockResolvedValueOnce({
        id: 'u-32',
        email: 'new@careerlens.dev',
        is_active: true,
        is_admin: false,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      })

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/register']}>
            <Routes>
              <Route path="/register" element={<RegisterPage />} />
              <Route path="/dashboard" element={<div>Dashboard</div>} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      const pwdInput = screen.getByLabelText(/^Password$/i) as HTMLInputElement
      const confirmInput = screen.getByLabelText(/Confirm Password/i) as HTMLInputElement
      expect(pwdInput.type).toBe('password')
      expect(confirmInput.type).toBe('password')

      await user.type(screen.getByLabelText(/Email Address/i), 'new@careerlens.dev')
      await user.type(pwdInput, 'StrongPass!8')
      await user.type(confirmInput, 'StrongPass!8')

      await user.click(screen.getByRole('button', { name: 'Show password' }))
      expect(pwdInput.type).toBe('text')
      expect(confirmInput.type).toBe('password')
      expect(regSpy).not.toHaveBeenCalled()

      await user.click(screen.getByRole('button', { name: 'Show confirm password' }))
      expect(confirmInput.type).toBe('text')
      expect(pwdInput.value).toBe('StrongPass!8')
      expect(confirmInput.value).toBe('StrongPass!8')

      await user.click(screen.getByRole('button', { name: /Create Account/i }))
      await waitFor(() => {
        expect(regSpy).toHaveBeenCalledWith({
          email: 'new@careerlens.dev',
          password: 'StrongPass!8',
        })
      })
    })
  })

  describe('Resume replacement summary & Opportunities auto-refresh', () => {
    it('shows reconciled removal counts and refreshes OpportunitiesPage when a new resume replaces the old one', async () => {
      localStorage.setItem('access_token', 'jwt.token')

      const resumeB: ResumeResponse = {
        id: 'res-b-32',
        candidate_profile_id: 'prof-32',
        filename: 'react_cv.txt',
        file_type: 'txt',
        status: 'parsed',
        created_at: '2026-12-18T10:00:00Z',
        parsed_data: {
          status: 'parsed',
          contact: { full_name: 'Jordan Frontend', email: 'j@example.com' },
          skills: [
            { skill: 'React', category: 'frontend', source_section: 'skills', evidence: 'React' },
          ],
          education: [],
          experience: [],
          projects: [],
          certifications: [],
          sections: {},
          raw_character_count: 150,
          normalized_character_count: 140,
          extracted_at: '2026-12-18T10:00:00Z',
        },
      }
      const syncResultB: ProfileSyncResult = {
        profile_id: 'prof-32',
        resume_id: 'res-b-32',
        fields_updated: ['full_name', 'summary'],
        skills_added: 1,
        educations_added: 0,
        experiences_added: 1,
        projects_added: 0,
        certifications_added: 0,
        skills_removed: 3,
        educations_removed: 0,
        experiences_removed: 1,
        projects_removed: 1,
        certifications_removed: 0,
        preserved_fields: ['linkedin_url'],
        message: 'Candidate profile successfully synchronized from resume.',
        personalization_status: 'completed',
        evaluated_matches_count: 20,
        recommended_opportunities_count: 1,
      }
      const profileB: ProfileDetailResponse = {
        id: 'prof-32',
        user_id: 'u-32',
        full_name: 'Jordan Frontend',
        headline: 'Frontend Developer',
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

      vi.spyOn(resumeService, 'listResumes').mockResolvedValue({ items: [], total: 0 })
      vi.spyOn(resumeService, 'uploadResume').mockResolvedValueOnce(resumeB)
      vi.spyOn(profileService, 'syncProfileFromResume').mockResolvedValueOnce(syncResultB)
      vi.spyOn(profileService, 'getMyProfile').mockResolvedValue(profileB)
      vi.spyOn(matchingService, 'listMatches').mockResolvedValue({
        items: [],
        total: 20,
        page: 1,
        page_size: 100,
        total_pages: 1,
      })
      vi.spyOn(recommendationService, 'getRecommendations').mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 12,
        total_pages: 0,
      })
      const getOppsSpy = vi.spyOn(opportunityService, 'getOpportunities').mockResolvedValue({
        items: [],
        total: 0,
        page: 1,
        page_size: 12,
        total_pages: 0,
      })

      render(
        <MemoryRouter>
          <PersonalizationProvider>
            <ResumePage />
            <OpportunitiesPage />
          </PersonalizationProvider>
        </MemoryRouter>
      )

      const fileInput = screen.getByTestId('resume-file-input')
      fireEvent.change(fileInput, {
        target: { files: [new File(['react cv'], 'react_cv.txt', { type: 'text/plain' })] },
      })
      fireEvent.click(screen.getByTestId('upload-submit-button'))

      expect(await screen.findByTestId('resume-page-sync-reconciled')).toHaveTextContent(
        /-3 skills/i
      )
      await waitFor(() => {
        expect(getOppsSpy.mock.calls.length).toBeGreaterThanOrEqual(2)
      })
    })
  })
})
