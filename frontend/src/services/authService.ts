/**
 * Authentication API service integrating with backend /api/v1/auth/* endpoints.
 */

import type {
  TokenResponse,
  UserLoginRequest,
  UserRegisterRequest,
  UserResponse,
} from '@/types/auth'

export const ACCESS_TOKEN_STORAGE_KEY = 'access_token'

export class AuthError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'AuthError'
    this.status = status
  }
}

export function getStoredAccessToken(): string | null {
  try {
    return localStorage.getItem(ACCESS_TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

export function setStoredAccessToken(token: string): void {
  try {
    localStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, token)
  } catch {
    // Ignore storage quota or sandbox restrictions
  }
}

export function clearStoredAccessToken(): void {
  try {
    localStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY)
  } catch {
    // Ignore storage errors
  }
}

async function parseErrorMessage(response: Response): Promise<string> {
  try {
    const data = await response.json()
    if (data && typeof data.detail === 'string') {
      return data.detail
    }
    if (data && Array.isArray(data.detail)) {
      return data.detail
        .map((err: { msg?: string }) => err.msg || 'Validation error')
        .join(', ')
    }
    if (data && typeof data.message === 'string') {
      return data.message
    }
  } catch {
    // Non-JSON response
  }

  if (response.status === 401) {
    return 'Invalid email or password.'
  }
  if (response.status === 403) {
    return 'Your account is inactive or access is restricted.'
  }
  if (response.status === 409) {
    return 'A user with this email address already exists.'
  }
  if (response.status === 422) {
    return 'Please check your email and password format and try again.'
  }
  if (response.status >= 500) {
    return 'Authentication service is temporarily unavailable. Please try again later.'
  }
  return `Authentication request failed with status ${response.status}.`
}

/**
 * Register a new candidate account via POST /api/v1/auth/register.
 */
export async function registerUser(
  payload: UserRegisterRequest
): Promise<UserResponse> {
  const response = await fetch('/api/v1/auth/register', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      email: payload.email.trim().toLowerCase(),
      password: payload.password,
    }),
  })

  if (!response.ok) {
    const errorMsg = await parseErrorMessage(response)
    throw new AuthError(errorMsg, response.status)
  }

  return response.json()
}

/**
 * Authenticate credentials via POST /api/v1/auth/login and return JWT token.
 */
export async function loginUser(
  payload: UserLoginRequest
): Promise<TokenResponse> {
  const response = await fetch('/api/v1/auth/login', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      email: payload.email.trim().toLowerCase(),
      password: payload.password,
    }),
  })

  if (!response.ok) {
    const errorMsg = await parseErrorMessage(response)
    throw new AuthError(errorMsg, response.status)
  }

  return response.json()
}

/**
 * Fetch the authenticated user's profile via GET /api/v1/auth/me.
 */
export async function getCurrentUser(token?: string): Promise<UserResponse> {
  const authToken = token || getStoredAccessToken()
  if (!authToken) {
    throw new AuthError('Authentication credentials were not provided.', 401)
  }

  const response = await fetch('/api/v1/auth/me', {
    method: 'GET',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${authToken}`,
    },
  })

  if (!response.ok) {
    const errorMsg = await parseErrorMessage(response)
    throw new AuthError(errorMsg, response.status)
  }

  return response.json()
}
