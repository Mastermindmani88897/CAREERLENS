import * as React from 'react'

import { useAuth } from '@/contexts/AuthContext'
import { listMatches } from '@/services/matchingService'
import {
  getMyProfile,
  getPersonalizationStatus,
  triggerPersonalization,
} from '@/services/profileService'
import { getRecommendations } from '@/services/recommendationService'
import type {
  PersonalizationJobStatus,
  ProfileDetailResponse,
  ProfileSyncResult,
} from '@/types/profile'
import type { RecommendationListResponse } from '@/types/recommendation'

const PERSONALIZATION_STORAGE_KEY = 'careerlens_personalization_version'

export interface PersonalizationContextValue {
  personalizationVersion: number
  profileVersionAt: string | null
  status: PersonalizationJobStatus
  profile: ProfileDetailResponse | null
  recommendations: RecommendationListResponse | null
  evaluatedMatchesTotal: number | null
  lastSyncResult: ProfileSyncResult | null
  error: string | null
  notifyProfileSynced: (syncResult: ProfileSyncResult) => Promise<void>
  notifyProfileMutated: (options?: { relevant?: boolean }) => Promise<void>
  retryPersonalization: () => Promise<void>
  clearPersonalizationNotice: () => void
}

const PersonalizationContext = React.createContext<PersonalizationContextValue | null>(null)

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

export function PersonalizationProvider({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, token } = useAuth()

  const [personalizationVersion, setPersonalizationVersion] = React.useState(0)
  const [profileVersionAt, setProfileVersionAt] = React.useState<string | null>(null)
  const [status, setStatus] = React.useState<PersonalizationJobStatus>('idle')
  const [profile, setProfile] = React.useState<ProfileDetailResponse | null>(null)
  const [recommendations, setRecommendations] =
    React.useState<RecommendationListResponse | null>(null)
  const [evaluatedMatchesTotal, setEvaluatedMatchesTotal] = React.useState<number | null>(null)
  const [lastSyncResult, setLastSyncResult] = React.useState<ProfileSyncResult | null>(null)
  const [error, setError] = React.useState<string | null>(null)

  const requestSeqRef = React.useRef(0)
  const mountedRef = React.useRef(true)

  React.useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  // Reset personalization state when user logs out
  React.useEffect(() => {
    if (!isAuthenticated) {
      requestSeqRef.current += 1
      setStatus('idle')
      setProfile(null)
      setRecommendations(null)
      setEvaluatedMatchesTotal(null)
      setLastSyncResult(null)
      setProfileVersionAt(null)
      setError(null)
    }
  }, [isAuthenticated])

  // Sync cross-tab personalization updates
  React.useEffect(() => {
    const handleStorage = (event: StorageEvent) => {
      if (event.key === PERSONALIZATION_STORAGE_KEY && event.newValue) {
        setPersonalizationVersion((v) => v + 1)
      }
    }
    window.addEventListener('storage', handleStorage)
    return () => window.removeEventListener('storage', handleStorage)
  }, [])

  const bumpCrossTabVersion = React.useCallback(() => {
    setPersonalizationVersion((v) => v + 1)
    try {
      localStorage.setItem(PERSONALIZATION_STORAGE_KEY, String(Date.now()))
    } catch {
      // Ignore storage quota / sandbox restriction
    }
  }, [])

  const fetchUpdatedCareerState = React.useCallback(
    async (seq: number) => {
      const authToken = token || localStorage.getItem('access_token')
      if (!authToken) return

      const [freshProfile, freshRecs, freshMatches] = await Promise.all([
        getMyProfile(authToken).catch(() => null),
        getRecommendations({ page: 1, page_size: 12 }, authToken),
        listMatches({ page: 1, page_size: 100 }, authToken).catch(() => null),
      ])

      if (!mountedRef.current || seq !== requestSeqRef.current) return

      if (freshProfile) {
        setProfile(freshProfile)
        setProfileVersionAt(freshProfile.updated_at)
      }
      setRecommendations(freshRecs)
      if (freshMatches) {
        setEvaluatedMatchesTotal(freshMatches.total)
      }
      setStatus('completed')
      setError(null)
      bumpCrossTabVersion()
    },
    [token, bumpCrossTabVersion]
  )

  const awaitBackgroundAndRefresh = React.useCallback(
    async (seq: number, initialStatus?: PersonalizationJobStatus) => {
      const authToken = token || localStorage.getItem('access_token')
      if (!authToken) return

      let currentStatus: PersonalizationJobStatus = initialStatus ?? 'processing'
      if (currentStatus === 'processing') {
        const delays = [150, 250, 400, 600, 900, 1200]
        for (const delay of delays) {
          if (!mountedRef.current || seq !== requestSeqRef.current) return
          await sleep(delay)
          if (!mountedRef.current || seq !== requestSeqRef.current) return
          try {
            const snapshot = await getPersonalizationStatus(authToken)
            currentStatus = snapshot.status
            if (snapshot.profile_updated_at) {
              setProfileVersionAt(snapshot.profile_updated_at)
            }
            if (currentStatus === 'completed') {
              setEvaluatedMatchesTotal(snapshot.evaluated_matches_count)
              break
            }
            if (currentStatus === 'failed') {
              setStatus('failed')
              setError(
                snapshot.last_error ||
                  'Failed to update personalized recommendations. Please retry.'
              )
              return
            }
          } catch {
            // If status endpoint is unavailable, continue to fetch directly
            break
          }
        }
      }

      if (!mountedRef.current || seq !== requestSeqRef.current) return
      await fetchUpdatedCareerState(seq)
    },
    [token, fetchUpdatedCareerState]
  )

  const notifyProfileSynced = React.useCallback(
    async (syncResult: ProfileSyncResult) => {
      const seq = ++requestSeqRef.current
      setLastSyncResult(syncResult)
      if (syncResult.profile_updated_at) {
        setProfileVersionAt(syncResult.profile_updated_at)
      }
      setError(null)

      // When backend sync returned explicit status, enter processing & await completion
      if (syncResult.personalization_status === 'failed') {
        setStatus('failed')
        setError('Background personalization encountered an issue. You can retry now.')
        return
      }

      setStatus('processing')
      try {
        await awaitBackgroundAndRefresh(seq, syncResult.personalization_status)
      } catch (err: unknown) {
        if (!mountedRef.current || seq !== requestSeqRef.current) return
        const msg =
          err instanceof Error
            ? err.message
            : 'Unable to refresh personalized recommendations.'
        setStatus('failed')
        setError(msg)
      }
    },
    [awaitBackgroundAndRefresh]
  )

  const notifyProfileMutated = React.useCallback(
    async (options?: { relevant?: boolean }) => {
      if (options?.relevant === false) return
      const seq = ++requestSeqRef.current
      setStatus('processing')
      setError(null)
      try {
        await awaitBackgroundAndRefresh(seq, 'processing')
      } catch (err: unknown) {
        if (!mountedRef.current || seq !== requestSeqRef.current) return
        const msg =
          err instanceof Error
            ? err.message
            : 'Unable to recalculate personalized recommendations.'
        setStatus('failed')
        setError(msg)
      }
    },
    [awaitBackgroundAndRefresh]
  )

  const retryPersonalization = React.useCallback(async () => {
    const authToken = token || localStorage.getItem('access_token')
    if (!authToken) return

    const seq = ++requestSeqRef.current
    setStatus('processing')
    setError(null)
    try {
      const snap = await triggerPersonalization(true, authToken)
      if (!mountedRef.current || seq !== requestSeqRef.current) return
      if (snap.status === 'failed') {
        setStatus('failed')
        setError(snap.last_error || 'Personalization retry failed.')
        return
      }
      await fetchUpdatedCareerState(seq)
    } catch (err: unknown) {
      if (!mountedRef.current || seq !== requestSeqRef.current) return
      const msg =
        err instanceof Error ? err.message : 'Unable to retry personalization.'
      setStatus('failed')
      setError(msg)
    }
  }, [token, fetchUpdatedCareerState])

  const clearPersonalizationNotice = React.useCallback(() => {
    setError(null)
    if (status === 'completed') {
      setStatus('idle')
    }
  }, [status])

  const value = React.useMemo<PersonalizationContextValue>(
    () => ({
      personalizationVersion,
      profileVersionAt,
      status,
      profile,
      recommendations,
      evaluatedMatchesTotal,
      lastSyncResult,
      error,
      notifyProfileSynced,
      notifyProfileMutated,
      retryPersonalization,
      clearPersonalizationNotice,
    }),
    [
      personalizationVersion,
      profileVersionAt,
      status,
      profile,
      recommendations,
      evaluatedMatchesTotal,
      lastSyncResult,
      error,
      notifyProfileSynced,
      notifyProfileMutated,
      retryPersonalization,
      clearPersonalizationNotice,
    ]
  )

  return (
    <PersonalizationContext.Provider value={value}>
      {children}
    </PersonalizationContext.Provider>
  )
}

export function usePersonalization(): PersonalizationContextValue {
  const ctx = React.useContext(PersonalizationContext)
  if (!ctx) {
    return {
      personalizationVersion: 0,
      profileVersionAt: null,
      status: 'idle',
      profile: null,
      recommendations: null,
      evaluatedMatchesTotal: null,
      lastSyncResult: null,
      error: null,
      notifyProfileSynced: async () => {},
      notifyProfileMutated: async () => {},
      retryPersonalization: async () => {},
      clearPersonalizationNotice: () => {},
    }
  }
  return ctx
}
