/**
 * Phase 27 External Application Autofill API Service.
 * Interfaces with /api/v1/autofill/* endpoints for preparation, inspection,
 * preview retrieval, and session cancellation.
 */

import type {
  AutofillExecuteRequest,
  AutofillExecutionResponse,
  AutofillPreviewResponse,
  AutofillSessionResponse,
  DetectedFieldsResponse,
  ExecutionFieldResultsResponse,
  ExecutionSummaryResponse,
  FieldMappingsResponse,
  MissingFieldsResponse,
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
