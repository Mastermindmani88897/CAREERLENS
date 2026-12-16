import * as React from 'react'

import {
  AuthError,
  clearStoredAccessToken,
  getCurrentUser,
  getStoredAccessToken,
  loginUser,
  registerUser,
  setStoredAccessToken,
} from '@/services/authService'
import type { UserResponse } from '@/types/auth'

export interface AuthContextValue {
  user: UserResponse | null
  token: string | null
  isAuthenticated: boolean
  isLoading: boolean
  login: (email: string, password: string) => Promise<UserResponse>
  register: (email: string, password: string) => Promise<UserResponse>
  logout: () => void
  refreshUser: () => Promise<UserResponse | null>
}

const AuthContext = React.createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = React.useState<string | null>(() =>
    getStoredAccessToken()
  )
  const [user, setUser] = React.useState<UserResponse | null>(null)
  const [isLoading, setIsLoading] = React.useState<boolean>(() =>
    Boolean(getStoredAccessToken())
  )

  const logout = React.useCallback(() => {
    clearStoredAccessToken()
    setToken(null)
    setUser(null)
    setIsLoading(false)
  }, [])

  const refreshUser = React.useCallback(async (): Promise<UserResponse | null> => {
    const activeToken = getStoredAccessToken()
    if (!activeToken) {
      setToken(null)
      setUser(null)
      setIsLoading(false)
      return null
    }

    try {
      const me = await getCurrentUser(activeToken)
      setToken(activeToken)
      setUser(me)
      return me
    } catch (err) {
      if (err instanceof AuthError && (err.status === 401 || err.status === 403)) {
        clearStoredAccessToken()
        setToken(null)
        setUser(null)
      }
      return null
    } finally {
      setIsLoading(false)
    }
  }, [])

  React.useEffect(() => {
    let mounted = true
    const stored = getStoredAccessToken()
    if (!stored) {
      setIsLoading(false)
      return
    }

    getCurrentUser(stored)
      .then((me) => {
        if (mounted) {
          setToken(stored)
          setUser(me)
        }
      })
      .catch((err) => {
        if (!mounted) return
        if (err instanceof AuthError && (err.status === 401 || err.status === 403)) {
          clearStoredAccessToken()
          setToken(null)
          setUser(null)
        }
      })
      .finally(() => {
        if (mounted) {
          setIsLoading(false)
        }
      })

    return () => {
      mounted = false
    }
  }, [])

  // Sync logout/login across browser tabs
  React.useEffect(() => {
    const handleStorage = (event: StorageEvent) => {
      if (event.key === 'access_token') {
        if (!event.newValue) {
          setToken(null)
          setUser(null)
        } else {
          setToken(event.newValue)
          void refreshUser()
        }
      }
    }
    window.addEventListener('storage', handleStorage)
    return () => window.removeEventListener('storage', handleStorage)
  }, [refreshUser])

  const login = React.useCallback(
    async (email: string, password: string): Promise<UserResponse> => {
      const tokenRes = await loginUser({ email, password })
      setStoredAccessToken(tokenRes.access_token)
      setToken(tokenRes.access_token)

      try {
        const me = await getCurrentUser(tokenRes.access_token)
        setUser(me)
        return me
      } catch (err) {
        clearStoredAccessToken()
        setToken(null)
        setUser(null)
        throw err
      }
    },
    []
  )

  const register = React.useCallback(
    async (email: string, password: string): Promise<UserResponse> => {
      await registerUser({ email, password })
      // Backend /register returns UserResponse; sign in immediately to obtain JWT
      return login(email, password)
    },
    [login]
  )

  const value = React.useMemo<AuthContextValue>(
    () => ({
      user,
      token,
      isAuthenticated: Boolean(token),
      isLoading,
      login,
      register,
      logout,
      refreshUser,
    }),
    [user, token, isLoading, login, register, logout, refreshUser]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext)
  if (!ctx) {
    // Safe fallback if a component is rendered in isolation without AuthProvider
    const stored = getStoredAccessToken()
    return {
      user: null,
      token: stored,
      isAuthenticated: Boolean(stored),
      isLoading: false,
      login: async (email: string, password: string) => {
        const res = await loginUser({ email, password })
        setStoredAccessToken(res.access_token)
        return getCurrentUser(res.access_token)
      },
      register: async (email: string, password: string) => {
        await registerUser({ email, password })
        const res = await loginUser({ email, password })
        setStoredAccessToken(res.access_token)
        return getCurrentUser(res.access_token)
      },
      logout: () => {
        clearStoredAccessToken()
      },
      refreshUser: async () => null,
    }
  }
  return ctx
}
