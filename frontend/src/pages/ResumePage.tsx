import * as React from 'react'
import { Link } from 'react-router-dom'
import {
  AlertCircle,
  CheckCircle2,
  FileText,
  FolderOpen,
  Loader2,
  RefreshCw,
  Sparkles,
  Upload,
} from 'lucide-react'

import { ResumeExtractionPreview } from '@/components/resume/ResumeExtractionPreview'
import { ResumeUploadCard } from '@/components/resume/ResumeUploadCard'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { usePersonalization } from '@/contexts/PersonalizationContext'
import { syncProfileFromResume } from '@/services/profileService'
import { getResume, listResumes } from '@/services/resumeService'
import type { ProfileSyncResult } from '@/types/profile'
import type { ResumeResponse } from '@/types/resume'

export function ResumePage() {
  const {
    status: personalizationStatus,
    recommendations: liveRecommendations,
    evaluatedMatchesTotal,
    error: personalizationError,
    notifyProfileSynced,
    retryPersonalization,
  } = usePersonalization()

  const [resumes, setResumes] = React.useState<ResumeResponse[]>([])
  const [activeResume, setActiveResume] = React.useState<ResumeResponse | null>(null)
  const [loadingList, setLoadingList] = React.useState(false)
  const [listError, setListError] = React.useState<string | null>(null)
  const [loadingDetailId, setLoadingDetailId] = React.useState<string | null>(null)

  // Profile synchronization state
  const [isSyncing, setIsSyncing] = React.useState(false)
  const [syncResult, setSyncResult] = React.useState<ProfileSyncResult | null>(null)
  const [syncError, setSyncError] = React.useState<string | null>(null)
  const syncSeqRef = React.useRef(0)

  const fetchUploadedResumes = React.useCallback(async () => {
    const token = localStorage.getItem('access_token')
    if (!token) return

    setLoadingList(true)
    setListError(null)
    try {
      const data = await listResumes(token)
      setResumes(data.items)
      setActiveResume((current) => current ?? data.items[0] ?? null)
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : 'Failed to load uploaded resumes.'
      setListError(msg)
    } finally {
      setLoadingList(false)
    }
  }, [])

  React.useEffect(() => {
    void fetchUploadedResumes()
  }, [fetchUploadedResumes])

  const handleSyncToProfile = React.useCallback(
    async (resumeIdOverride?: string) => {
      const targetId = resumeIdOverride ?? activeResume?.id
      if (!targetId) return

      const seq = ++syncSeqRef.current
      setIsSyncing(true)
      setSyncError(null)
      setSyncResult(null)
      try {
        const result = await syncProfileFromResume(targetId)
        if (seq !== syncSeqRef.current) return
        setSyncResult(result)
        await notifyProfileSynced(result)
      } catch (err: unknown) {
        if (seq !== syncSeqRef.current) return
        const msg =
          err instanceof Error
            ? err.message
            : 'Failed to synchronize resume with candidate profile.'
        setSyncError(msg)
      } finally {
        if (seq === syncSeqRef.current) {
          setIsSyncing(false)
        }
      }
    },
    [activeResume, notifyProfileSynced]
  )

  const handleUploadSuccess = (resume: ResumeResponse) => {
    setResumes((prev) => [resume, ...prev.filter((item) => item.id !== resume.id)])
    setActiveResume(resume)
    setSyncResult(null)
    setSyncError(null)

    // Automatically synchronize and recalculate recommendations when signed in
    if (resume.status === 'parsed' && localStorage.getItem('access_token')) {
      void handleSyncToProfile(resume.id)
    }
  }

  const handleSelectResume = async (resume: ResumeResponse) => {
    syncSeqRef.current += 1
    setIsSyncing(false)
    setSyncResult(null)
    setSyncError(null)

    if (resume.parsed_data) {
      setActiveResume(resume)
      return
    }

    setLoadingDetailId(resume.id)
    try {
      const detail = await getResume(resume.id)
      setActiveResume(detail)
      setResumes((prev) =>
        prev.map((item) => (item.id === detail.id ? detail : item))
      )
    } catch (err: unknown) {
      setActiveResume(resume)
      const msg =
        err instanceof Error ? err.message : 'Failed to fetch resume details.'
      setListError(msg)
    } finally {
      setLoadingDetailId(null)
    }
  }

  return (
    <div className="space-y-8 pb-12">
      {/* Header Banner */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 border-b border-border/80 pb-6">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-foreground">
              Resume Parsing & Intelligence
            </h1>
            <Badge variant="outline" className="text-xs font-medium">
              Live Pipeline
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            Upload, inspect, and synchronize deterministic resume extractions with your candidate profile.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Badge variant="secondary" className="text-xs py-1 px-2.5">
            <FileText className="mr-1.5 h-3.5 w-3.5 text-primary" aria-hidden="true" />
            PDF &bull; DOCX &bull; TXT
          </Badge>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-start">
        {/* Left Column: Upload Card & Uploaded Resumes Selector */}
        <div
          className={
            activeResume || resumes.length > 0 || loadingList
              ? 'lg:col-span-5 space-y-6'
              : 'lg:col-span-8 lg:col-start-3 space-y-6'
          }
        >
          <ResumeUploadCard onUploadSuccess={handleUploadSuccess} />

          {/* Saved Resumes List */}
          {(loadingList || listError || resumes.length > 0) && (
            <Card data-testid="uploaded-resumes-card">
              <CardHeader className="pb-3">
                <div className="flex items-center justify-between gap-2">
                  <CardTitle className="text-base flex items-center gap-2">
                    <FolderOpen className="h-4 w-4 text-primary" aria-hidden="true" />
                    Uploaded Resumes ({resumes.length})
                  </CardTitle>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => void fetchUploadedResumes()}
                    disabled={loadingList}
                    aria-label="Refresh uploaded resumes"
                  >
                    <RefreshCw
                      className={`h-3.5 w-3.5 ${loadingList ? 'animate-spin' : ''}`}
                      aria-hidden="true"
                    />
                  </Button>
                </div>
                <CardDescription className="text-xs">
                  Select any previously uploaded resume to inspect or synchronize with your profile.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-2">
                {loadingList && resumes.length === 0 && (
                  <div className="flex items-center gap-2 py-4 text-xs text-muted-foreground">
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    <span>Loading uploaded resumes...</span>
                  </div>
                )}

                {listError && (
                  <div
                    role="alert"
                    className="flex items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive"
                  >
                    <span>{listError}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void fetchUploadedResumes()}
                    >
                      Retry
                    </Button>
                  </div>
                )}

                {resumes.map((resume) => {
                  const isSelected = activeResume?.id === resume.id
                  return (
                    <button
                      key={resume.id}
                      type="button"
                      onClick={() => void handleSelectResume(resume)}
                      data-testid={`resume-item-${resume.id}`}
                      className={`w-full text-left rounded-lg border p-3 transition-colors flex items-center justify-between gap-3 ${
                        isSelected
                          ? 'border-primary bg-primary/5'
                          : 'border-border hover:border-primary/40 hover:bg-muted/40'
                      }`}
                    >
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-foreground truncate">
                          {resume.filename}
                        </p>
                        <p className="text-[11px] text-muted-foreground mt-0.5">
                          {resume.file_type.toUpperCase()} &bull;{' '}
                          {new Date(resume.created_at).toLocaleDateString()}
                        </p>
                      </div>
                      <div className="flex items-center gap-2 shrink-0">
                        {loadingDetailId === resume.id && (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-primary" />
                        )}
                        <Badge
                          variant={isSelected ? 'default' : 'secondary'}
                          className="capitalize text-[10px]"
                        >
                          {resume.status}
                        </Badge>
                      </div>
                    </button>
                  )
                })}
              </CardContent>
            </Card>
          )}

          {!activeResume && resumes.length === 0 && !loadingList && (
            <div className="mt-6 rounded-xl border border-dashed border-border/80 p-6 text-center text-xs text-muted-foreground space-y-2">
              <div className="flex justify-center">
                <div className="rounded-full bg-primary/10 p-2.5 text-primary">
                  <Sparkles className="h-4 w-4" aria-hidden="true" />
                </div>
              </div>
              <p className="font-semibold text-foreground">
                Deterministic Extraction Guarantee
              </p>
              <p className="max-w-md mx-auto">
                Your resume is parsed locally using deterministic extraction and can be synchronized
                non-destructively with your candidate profile for semantic and hybrid matching.
              </p>
            </div>
          )}
        </div>

        {/* Right Column: Parsed Results Preview & Profile Sync */}
        {activeResume && (
          <div className="lg:col-span-7 space-y-4">
            <Card className="border-primary/20 bg-primary/5">
              <CardContent className="p-4 space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div>
                    <p className="text-sm font-semibold text-foreground">
                      Synchronize &ldquo;{activeResume.filename}&rdquo; to Profile
                    </p>
                    <p className="text-xs text-muted-foreground">
                      Safely merge extracted skills, education, and experience into your candidate profile without overwriting manual edits.
                    </p>
                  </div>
                  <Button
                    type="button"
                    size="sm"
                    onClick={() => void handleSyncToProfile()}
                    disabled={isSyncing}
                    data-testid="resume-page-sync-btn"
                    className="shrink-0"
                  >
                    {isSyncing ? (
                      <>
                        <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />
                        Synchronizing...
                      </>
                    ) : (
                      <>
                        <Sparkles className="mr-2 h-4 w-4" aria-hidden="true" />
                        Sync to Profile
                      </>
                    )}
                  </Button>
                </div>

                {syncError && (
                  <div
                    role="alert"
                    className="flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive"
                  >
                    <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                    <span>{syncError}</span>
                  </div>
                )}

                {syncResult && (
                  <div
                    data-testid="resume-page-sync-success"
                    className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-xs space-y-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-emerald-700 dark:text-emerald-300 flex items-center gap-1.5">
                        <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                        {syncResult.message}
                      </span>
                      <Link
                        to="/profile"
                        className="font-semibold text-primary hover:underline shrink-0"
                      >
                        View Profile &rarr;
                      </Link>
                    </div>
                    <p className="text-muted-foreground">
                      Added: +{syncResult.skills_added} skills, +{syncResult.educations_added} education, +{syncResult.experiences_added} experience, +{syncResult.projects_added} projects, +{syncResult.certifications_added} certifications.
                    </p>
                    {((syncResult.skills_removed ?? 0) +
                      (syncResult.educations_removed ?? 0) +
                      (syncResult.experiences_removed ?? 0) +
                      (syncResult.projects_removed ?? 0) +
                      (syncResult.certifications_removed ?? 0)) > 0 && (
                      <p
                        data-testid="resume-page-sync-reconciled"
                        className="text-muted-foreground"
                      >
                        Reconciled obsolete resume entries: -{syncResult.skills_removed ?? 0} skills, -
                        {syncResult.educations_removed ?? 0} education, -
                        {syncResult.experiences_removed ?? 0} experience, -
                        {syncResult.projects_removed ?? 0} projects, -
                        {syncResult.certifications_removed ?? 0} certifications.
                      </p>
                    )}
                  </div>
                )}

                {personalizationStatus === 'processing' && (
                  <div
                    data-testid="resume-personalization-processing"
                    className="flex items-center gap-2 rounded-lg border border-primary/25 bg-background/80 p-3 text-xs text-foreground"
                  >
                    <Loader2 className="h-4 w-4 animate-spin text-primary shrink-0" aria-hidden="true" />
                    <span>Updating personalized opportunities and hybrid match rankings for your latest resume...</span>
                  </div>
                )}

                {personalizationStatus === 'failed' && (
                  <div
                    role="alert"
                    data-testid="resume-personalization-error"
                    className="flex items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-xs text-destructive"
                  >
                    <span>{personalizationError || 'Recommendation recalculation failed.'}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void retryPersonalization()}
                    >
                      Retry Matching
                    </Button>
                  </div>
                )}

                {personalizationStatus === 'completed' && liveRecommendations && (
                  <div
                    data-testid="resume-personalization-ready"
                    className="rounded-lg border border-primary/25 bg-background/90 p-3 text-xs space-y-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-foreground flex items-center gap-1.5">
                        <Sparkles className="h-3.5 w-3.5 text-primary shrink-0" aria-hidden="true" />
                        {liveRecommendations.total > 0
                          ? `Recommendations updated: ${liveRecommendations.total} opportunities ranked${evaluatedMatchesTotal !== null ? ` (${evaluatedMatchesTotal} hybrid matches ready)` : ''}`
                          : 'No matching opportunities found yet for your updated profile.'}
                      </span>
                      <Link
                        to="/recommendations"
                        className="font-semibold text-primary hover:underline shrink-0"
                      >
                        Explore Recommendations &rarr;
                      </Link>
                    </div>
                    {liveRecommendations.items.length > 0 && (
                      <ul className="space-y-1.5 pt-1 border-t border-border/60">
                        {liveRecommendations.items.slice(0, 3).map((rec) => (
                          <li
                            key={rec.id}
                            className="flex items-center justify-between gap-2 text-[11px]"
                          >
                            <Link
                              to={`/opportunities/${rec.id}`}
                              className="font-medium text-foreground hover:text-primary truncate"
                            >
                              {rec.title} — {rec.company}
                            </Link>
                            <span className="shrink-0 font-semibold text-primary">
                              {rec.match_score !== null && rec.match_score !== undefined
                                ? `${Math.round(rec.match_score * 100)}% Match`
                                : `Cosine ${rec.semantic_similarity.toFixed(2)}`}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </CardContent>
            </Card>

            <div className="flex items-center justify-between">
              <h2 className="text-lg font-bold text-foreground flex items-center gap-2">
                <Upload className="h-4 w-4 text-primary" aria-hidden="true" />
                Extracted Career Profile
              </h2>
              <span className="text-xs text-muted-foreground">
                Document ID: {activeResume.id.slice(0, 8)}...
              </span>
            </div>

            <ResumeExtractionPreview resume={activeResume} />
          </div>
        )}
      </div>
    </div>
  )
}
