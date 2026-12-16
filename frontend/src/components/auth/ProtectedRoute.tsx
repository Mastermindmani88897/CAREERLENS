import * as React from 'react'
import { Navigate, useLocation } from 'react-router-dom'

import { LoadingState } from '@/components/ui/loading-state'
import { useAuth } from '@/contexts/AuthContext'

interface ProtectedRouteProps {
  children: React.ReactNode
}

/**
 * Route guard ensuring unauthenticated users are redirected to /login
 * while preserving the intended destination path.
 */
export function ProtectedRoute({ children }: ProtectedRouteProps) {
  const { isAuthenticated, isLoading } = useAuth()
  const location = useLocation()

  if (isLoading) {
    return (
      <div className="py-16" data-testid="auth-session-loading">
        <LoadingState message="Verifying your session..." />
      </div>
    )
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />
  }

  return <>{children}</>
}
