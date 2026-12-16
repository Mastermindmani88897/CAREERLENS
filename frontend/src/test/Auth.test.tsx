import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from '@/App'
import { ProtectedRoute } from '@/components/auth/ProtectedRoute'
import { Navbar } from '@/components/layout/Navbar'
import { AuthProvider } from '@/contexts/AuthContext'
import { LoginPage } from '@/pages/LoginPage'
import { RegisterPage } from '@/pages/RegisterPage'
import * as authService from '@/services/authService'
import type { UserResponse } from '@/types/auth'

const mockUser: UserResponse = {
  id: 'u1111111-1111-1111-1111-111111111111',
  email: 'candidate@careerlens.dev',
  is_active: true,
  is_admin: false,
  created_at: '2026-10-01T10:00:00Z',
  updated_at: '2026-10-01T10:00:00Z',
}

describe('Phase P0 Authentication Service & UI Integration', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
    window.history.pushState({}, '', '/')
  })

  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  describe('authService API contracts', () => {
    it('calls POST /api/v1/auth/register with normalized email', async () => {
      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify(mockUser), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        })
      )

      const user = await authService.registerUser({
        email: '  Candidate@CareerLens.DEV ',
        password: 'StrongPassword123!',
      })

      expect(user.email).toBe('candidate@careerlens.dev')
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/v1/auth/register',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            email: 'candidate@careerlens.dev',
            password: 'StrongPassword123!',
          }),
        })
      )
    })

    it('calls POST /api/v1/auth/login and throws AuthError on 401', async () => {
      vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Invalid email or password.' }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        })
      )

      await expect(
        authService.loginUser({
          email: 'candidate@careerlens.dev',
          password: 'wrong-password',
        })
      ).rejects.toThrow('Invalid email or password.')
    })

    it('calls GET /api/v1/auth/me with Bearer token', async () => {
      const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
        new Response(JSON.stringify(mockUser), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      )

      const me = await authService.getCurrentUser('jwt.token.value')
      expect(me.id).toBe(mockUser.id)
      expect(fetchSpy).toHaveBeenCalledWith(
        '/api/v1/auth/me',
        expect.objectContaining({
          method: 'GET',
          headers: expect.objectContaining({
            Authorization: 'Bearer jwt.token.value',
          }),
        })
      )
    })
  })

  describe('LoginPage integration', () => {
    it('validates email and password locally before calling API', async () => {
      const loginSpy = vi.spyOn(authService, 'loginUser')
      const user = userEvent.setup()

      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/login']}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      await user.click(screen.getByRole('button', { name: /Sign In/i }))
      expect(
        await screen.findByText(/Please enter a valid email address/i)
      ).toBeInTheDocument()
      expect(loginSpy).not.toHaveBeenCalled()
    })

    it('logs in via backend API, persists token, and navigates to destination', async () => {
      vi.spyOn(authService, 'loginUser').mockResolvedValueOnce({
        access_token: 'real.jwt.token',
        token_type: 'bearer',
      })
      vi.spyOn(authService, 'getCurrentUser').mockResolvedValueOnce(mockUser)

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter
            initialEntries={[
              { pathname: '/login', state: { from: { pathname: '/profile' } } },
            ]}
          >
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route
                path="/profile"
                element={<div data-testid="profile-destination">Profile View</div>}
              />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      await user.type(
        screen.getByLabelText(/Email Address/i),
        'candidate@careerlens.dev'
      )
      await user.type(screen.getByLabelText(/Password/i), 'Password123!')
      await user.click(screen.getByRole('button', { name: /Sign In/i }))

      expect(
        await screen.findByTestId('profile-destination')
      ).toBeInTheDocument()
      expect(localStorage.getItem('access_token')).toBe('real.jwt.token')
    })

    it('displays backend error message when login fails', async () => {
      vi.spyOn(authService, 'loginUser').mockRejectedValueOnce(
        new authService.AuthError('Invalid email or password.', 401)
      )

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/login']}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      await user.type(
        screen.getByLabelText(/Email Address/i),
        'candidate@careerlens.dev'
      )
      await user.type(screen.getByLabelText(/Password/i), 'WrongPass123!')
      await user.click(screen.getByRole('button', { name: /Sign In/i }))

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Invalid email or password.'
      )
      expect(localStorage.getItem('access_token')).toBeNull()
    })
  })

  describe('RegisterPage integration', () => {
    it('validates password match before calling backend register API', async () => {
      const registerSpy = vi.spyOn(authService, 'registerUser')
      const user = userEvent.setup()

      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/register']}>
            <Routes>
              <Route path="/register" element={<RegisterPage />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      await user.type(
        screen.getByLabelText(/Email Address/i),
        'newuser@careerlens.dev'
      )
      await user.type(screen.getByLabelText(/^Password$/i), 'Password123!')
      await user.type(
        screen.getByLabelText(/Confirm Password/i),
        'DifferentPass123!'
      )
      await user.click(screen.getByRole('button', { name: /Create Account/i }))

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Passwords do not match.'
      )
      expect(registerSpy).not.toHaveBeenCalled()
    })

    it('registers user, signs in automatically, and redirects to dashboard', async () => {
      const regSpy = vi
        .spyOn(authService, 'registerUser')
        .mockResolvedValueOnce(mockUser)
      vi.spyOn(authService, 'loginUser').mockResolvedValueOnce({
        access_token: 'new.jwt.token',
        token_type: 'bearer',
      })
      vi.spyOn(authService, 'getCurrentUser').mockResolvedValueOnce(mockUser)

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/register']}>
            <Routes>
              <Route path="/register" element={<RegisterPage />} />
              <Route
                path="/dashboard"
                element={<div data-testid="dashboard-dest">Dashboard</div>}
              />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      await user.type(
        screen.getByLabelText(/Email Address/i),
        'candidate@careerlens.dev'
      )
      await user.type(screen.getByLabelText(/^Password$/i), 'Password123!')
      await user.type(
        screen.getByLabelText(/Confirm Password/i),
        'Password123!'
      )
      await user.click(screen.getByRole('button', { name: /Create Account/i }))

      expect(await screen.findByTestId('dashboard-dest')).toBeInTheDocument()
      expect(regSpy).toHaveBeenCalledWith({
        email: 'candidate@careerlens.dev',
        password: 'Password123!',
      })
      expect(localStorage.getItem('access_token')).toBe('new.jwt.token')
    })
  })

  describe('Session persistence, ProtectedRoute & Logout', () => {
    it('hydrates authenticated session from localStorage and signs out cleanly', async () => {
      localStorage.setItem('access_token', 'persisted.jwt.token')
      vi.spyOn(authService, 'getCurrentUser').mockResolvedValueOnce(mockUser)

      const user = userEvent.setup()
      render(
        <AuthProvider>
          <MemoryRouter initialEntries={['/protected']}>
            <Navbar />
            <Routes>
              <Route
                path="/protected"
                element={
                  <ProtectedRoute>
                    <div data-testid="secret-view">Candidate Content</div>
                  </ProtectedRoute>
                }
              />
              <Route path="/login" element={<LoginPage />} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      )

      expect(await screen.findByTestId('secret-view')).toBeInTheDocument()
      expect(screen.getByText('candidate@careerlens.dev')).toBeInTheDocument()

      await user.click(screen.getByTestId('logout-button'))

      expect(
        await screen.findByRole('heading', { name: /Sign In to CareerLens/i })
      ).toBeInTheDocument()
      expect(localStorage.getItem('access_token')).toBeNull()
    })

    it('clears expired token on 401 from /auth/me and redirects protected routes to /login', async () => {
      localStorage.setItem('access_token', 'expired.token')
      vi.spyOn(authService, 'getCurrentUser').mockRejectedValueOnce(
        new authService.AuthError('Token has expired.', 401)
      )

      window.history.pushState({}, '', '/dashboard')
      render(<App />)

      expect(
        await screen.findByRole('heading', { name: /Sign In to CareerLens/i })
      ).toBeInTheDocument()
      await waitFor(() => {
        expect(localStorage.getItem('access_token')).toBeNull()
      })
    })
  })
})
