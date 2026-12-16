/**
 * Authentication TypeScript interfaces matching backend app/schemas/auth.py.
 */

export interface UserRegisterRequest {
  email: string
  password: string
}

export interface UserLoginRequest {
  email: string
  password: string
}

export interface TokenResponse {
  access_token: string
  token_type: string
}

export interface UserResponse {
  id: string
  email: string
  is_active: boolean
  is_admin: boolean
  created_at: string
  updated_at: string
}
