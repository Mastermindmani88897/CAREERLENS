/**
 * Phase 27 External Application Autofill API Service.
 * Interfaces with /api/v1/autofill/* endpoints for preparation, inspection,
 * preview retrieval, and session cancellation.
 */

import type {
  ApplicationPreparationPacketResponse,
  ApplicationQuestionsResponse,
  AutofillCapabilitiesResponse,
  AutofillExecuteRequest,
  AutofillExecutionResponse,
  AutofillPreviewResponse,
  AutofillSessionListResponse,
  AutofillSessionResponse,
  ConfirmAnswersRequest,
  ConfirmSubmissionRequest,
  ConfirmSubmissionResponse,
  DetectedFieldsResponse,
  ExecutionFieldResultsResponse,
  ExecutionSummaryResponse,
  FieldMappingsResponse,
  FinalReviewResponse,
  MissingFieldsResponse,
  ReviewSummaryResponse,
  SaveAnswersRequest,
  SingleApplicationStateResponse,
  SubmissionReadinessResponse,
  SubmissionResultResponse,
  SubmissionVerificationResponse,
  SubmitApplicationRequest,
  SuggestedAnswersResponse,
  UpdateSingleAnswerRequest,
} from '@/types/autofill'

export class AutofillError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'AutofillError'
    this.status = status
  }
}

function getAuthHeaders(token?: string): Record<string, string> {
  const authToken = token || localStorage.getItem('access_token')
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  }
  if (authToken) {
    headers.Authorization = `Bearer ${authToken}`
  }
  return headers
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
    return 'Authentication required. Please sign in to prepare autofill.'
  }
  if (response.status === 404) {
    return 'Autofill session or candidate resource not found.'
  }
  if (response.status === 409) {
    return 'This autofill session can no longer be modified.'
  }
  if (response.status === 422) {
    return 'External application form could not be inspected.'
  }
  if (response.status === 503) {
    return 'External application autofill is currently disabled or unavailable.'
  }
  if (response.status >= 500) {
    return 'Server error during autofill preparation. Please try again later.'
  }
  return `Autofill request failed with status ${response.status}.`
}

export async function prepareAutofillSession(
  opportunityId: string,
  resumeId?: string | null,
  token?: string
): Promise<AutofillSessionResponse> {
  const response = await fetch('/api/v1/autofill/prepare', {
    method: 'POST',
    headers: getAuthHeaders(token),
    body: JSON.stringify({
      opportunity_id: opportunityId,
      ...(resumeId ? { resume_id: resumeId } : {}),
    }),
  })

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getAutofillSession(
  sessionId: string,
  token?: string
): Promise<AutofillSessionResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function inspectAutofillSession(
  sessionId: string,
  token?: string
): Promise<AutofillPreviewResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/inspect`,
    {
      method: 'POST',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getAutofillPreview(
  sessionId: string,
  token?: string
): Promise<AutofillPreviewResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/preview`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getDetectedFields(
  sessionId: string,
  token?: string
): Promise<DetectedFieldsResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/fields`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getFieldMappings(
  sessionId: string,
  token?: string
): Promise<FieldMappingsResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/mappings`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getMissingFields(
  sessionId: string,
  token?: string
): Promise<MissingFieldsResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/missing-fields`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function cancelAutofillSession(
  sessionId: string,
  token?: string
): Promise<AutofillSessionResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/cancel`,
    {
      method: 'POST',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function executeAutofillSession(
  sessionId: string,
  options: AutofillExecuteRequest = {},
  token?: string
): Promise<AutofillExecutionResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/execute`,
    {
      method: 'POST',
      headers: getAuthHeaders(token),
      body: JSON.stringify(options),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getAutofillExecution(
  sessionId: string,
  token?: string
): Promise<AutofillExecutionResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/execution`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getExecutionFields(
  sessionId: string,
  token?: string
): Promise<ExecutionFieldResultsResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/execution/fields`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

export async function getExecutionSummary(
  sessionId: string,
  token?: string
): Promise<ExecutionSummaryResponse> {
  const response = await fetch(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/execution/summary`,
    {
      method: 'GET',
      headers: getAuthHeaders(token),
    }
  )

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json()
}

async function requestAutofillJson<T>(
  url: string,
  method: 'GET' | 'POST' | 'PUT',
  token?: string,
  body?: unknown
): Promise<T> {
  const response = await fetch(url, {
    method,
    headers: getAuthHeaders(token),
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })

  if (!response.ok) {
    throw new AutofillError(await parseErrorMessage(response), response.status)
  }

  return response.json() as Promise<T>
}

export async function getApplicationQuestions(
  sessionId: string,
  token?: string
): Promise<ApplicationQuestionsResponse> {
  return requestAutofillJson<ApplicationQuestionsResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/questions`,
    'GET',
    token
  )
}

export async function getSuggestedAnswers(
  sessionId: string,
  token?: string
): Promise<SuggestedAnswersResponse> {
  return requestAutofillJson<SuggestedAnswersResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/suggested-answers`,
    'GET',
    token
  )
}

export async function saveApplicationAnswers(
  sessionId: string,
  payload: SaveAnswersRequest,
  token?: string
): Promise<ReviewSummaryResponse> {
  return requestAutofillJson<ReviewSummaryResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/answers`,
    'POST',
    token,
    payload
  )
}

export async function updateSingleAnswer(
  sessionId: string,
  fieldKey: string,
  payload: UpdateSingleAnswerRequest,
  token?: string
): Promise<ReviewSummaryResponse> {
  return requestAutofillJson<ReviewSummaryResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/answers/${encodeURIComponent(fieldKey)}`,
    'PUT',
    token,
    payload
  )
}

export async function confirmApplicationAnswers(
  sessionId: string,
  payload: ConfirmAnswersRequest = { confirm_all_answered: true },
  token?: string
): Promise<ReviewSummaryResponse> {
  return requestAutofillJson<ReviewSummaryResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/answers/confirm`,
    'POST',
    token,
    payload
  )
}

export async function getReviewSummary(
  sessionId: string,
  token?: string
): Promise<ReviewSummaryResponse> {
  return requestAutofillJson<ReviewSummaryResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/review`,
    'GET',
    token
  )
}

export async function getSubmissionReadiness(
  sessionId: string,
  token?: string
): Promise<SubmissionReadinessResponse> {
  return requestAutofillJson<SubmissionReadinessResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/readiness`,
    'GET',
    token
  )
}

export async function getFinalReview(
  sessionId: string,
  token?: string
): Promise<FinalReviewResponse> {
  return requestAutofillJson<FinalReviewResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/final-review`,
    'GET',
    token
  )
}

export async function confirmFinalSubmission(
  sessionId: string,
  payload: ConfirmSubmissionRequest,
  token?: string
): Promise<ConfirmSubmissionResponse> {
  return requestAutofillJson<ConfirmSubmissionResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/confirm-submission`,
    'POST',
    token,
    payload
  )
}

export async function submitConfirmedApplication(
  sessionId: string,
  payload: SubmitApplicationRequest = {},
  token?: string
): Promise<SubmissionResultResponse> {
  return requestAutofillJson<SubmissionResultResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/submit`,
    'POST',
    token,
    payload
  )
}

export async function getSubmissionStatus(
  sessionId: string,
  token?: string
): Promise<SubmissionResultResponse> {
  return requestAutofillJson<SubmissionResultResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/submission`,
    'GET',
    token
  )
}

export async function getSubmissionVerification(
  sessionId: string,
  token?: string
): Promise<SubmissionVerificationResponse> {
  return requestAutofillJson<SubmissionVerificationResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/verification`,
    'GET',
    token
  )
}

export async function getAutofillCapabilities(
  token?: string
): Promise<AutofillCapabilitiesResponse> {
  return requestAutofillJson<AutofillCapabilitiesResponse>(
    '/api/v1/autofill/capabilities',
    'GET',
    token
  )
}

export async function listAutofillSessions(
  opportunityId?: string,
  includeTerminal = false,
  token?: string
): Promise<AutofillSessionListResponse> {
  const query = new URLSearchParams()
  if (opportunityId) query.set('opportunity_id', opportunityId)
  if (includeTerminal) query.set('include_terminal', 'true')
  const qs = query.toString()
  return requestAutofillJson<AutofillSessionListResponse>(
    qs ? `/api/v1/autofill/sessions?${qs}` : '/api/v1/autofill/sessions',
    'GET',
    token
  )
}

export async function prepareApplicationPacket(
  opportunityId: string,
  options: {
    resumeId?: string | null
    customAnswers?: Record<string, string>
    saveApplicationDraft?: boolean
  } = {},
  token?: string
): Promise<ApplicationPreparationPacketResponse> {
  return requestAutofillJson<ApplicationPreparationPacketResponse>(
    '/api/v1/autofill/prepare-packet',
    'POST',
    token,
    {
      opportunity_id: opportunityId,
      ...(options.resumeId ? { resume_id: options.resumeId } : {}),
      ...(options.customAnswers ? { custom_answers: options.customAnswers } : {}),
      save_application_draft: options.saveApplicationDraft ?? true,
    }
  )
}

export async function savePreparationAnswers(
  sessionId: string,
  answers: Record<string, string>,
  notes?: string | null,
  token?: string
): Promise<ApplicationPreparationPacketResponse> {
  return requestAutofillJson<ApplicationPreparationPacketResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/preparation-answers`,
    'PUT',
    token,
    {
      answers,
      ...(notes !== undefined ? { notes } : {}),
    }
  )
}

export async function applySingleOpportunity(
  opportunityId: string,
  options: {
    resumeId?: string | null
    allowDirectCareer?: boolean
    openInteractive?: boolean
  } = {},
  token?: string
): Promise<SingleApplicationStateResponse> {
  return requestAutofillJson<SingleApplicationStateResponse>(
    '/api/v1/autofill/apply',
    'POST',
    token,
    {
      opportunity_id: opportunityId,
      ...(options.resumeId ? { resume_id: options.resumeId } : {}),
      allow_direct_career: options.allowDirectCareer ?? true,
      open_interactive: options.openInteractive ?? true,
    }
  )
}

export async function applySingleOpportunityAnswers(
  sessionId: string,
  answers: Record<string, unknown>,
  notes?: string | null,
  token?: string
): Promise<SingleApplicationStateResponse> {
  return requestAutofillJson<SingleApplicationStateResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/apply-answers`,
    'POST',
    token,
    {
      answers,
      ...(notes !== undefined ? { notes } : {}),
    }
  )
}

export async function verifyPortalSubmission(
  sessionId: string,
  waitSeconds = 1.5,
  token?: string
): Promise<SingleApplicationStateResponse> {
  return requestAutofillJson<SingleApplicationStateResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/verify-portal-submission`,
    'POST',
    token,
    { wait_seconds: waitSeconds }
  )
}

export async function getSingleApplicationState(
  sessionId: string,
  token?: string
): Promise<SingleApplicationStateResponse> {
  return requestAutofillJson<SingleApplicationStateResponse>(
    `/api/v1/autofill/${encodeURIComponent(sessionId)}/state`,
    'GET',
    token
  )
}
