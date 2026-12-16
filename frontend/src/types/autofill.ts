/**
 * TypeScript interfaces for Phase 27 External Application Autofill (Phases 27.2 & 27.3).
 * Mirrors backend schemas from app/schemas/autofill.py.
 */

export type ATSProvider = 'greenhouse' | 'lever' | 'unsupported'

export type AutofillSessionStatus =
  | 'preparation_pending'
  | 'data_mapped'
  | 'candidate_review'
  | 'assistant_launched'
  | 'fields_populated'
  | 'awaiting_candidate_action'
  | 'awaiting_confirmation'
  | 'submitted_verified'
  | 'submission_uncertain'
  | 'failed'
  | 'cancelled'

export interface FieldOption {
  value: string
  label: string
}

export interface FieldLocatorStrategy {
  strategy: string
  value: string
  fallback_selectors: string[]
}

export interface DetectedFormField {
  field_key: string
  field_type: string
  label: string
  accessible_name: string
  required: boolean
  name_attr?: string | null
  id_attr?: string | null
  autocomplete?: string | null
  placeholder?: string | null
  description?: string | null
  options: FieldOption[]
  accept?: string | null
  locator_strategy?: FieldLocatorStrategy | null
}

export interface FieldMappingItem {
  field_key: string
  label: string
  field_type: string
  required: boolean
  candidate_source?: string | null
  mapped_value?: unknown
  confidence: 'high' | 'medium' | 'low' | 'none' | string
  mapping_status: 'mapped' | 'uncertain' | 'missing' | 'unmapped' | string
  requires_review: boolean
  reason?: string | null
}

export interface MissingFieldItem {
  field_key: string
  label: string
  field_type: string
  candidate_source?: string | null
  reason: string
}

export interface AutofillPreviewSummary {
  total_detected_fields: number
  mapped_count: number
  uncertain_count: number
  missing_required_count: number
  unmapped_count: number
  ready_for_review: boolean
}

export interface AutofillSessionResponse {
  id: string
  candidate_profile_id: string
  opportunity_id: string
  resume_id?: string | null
  ats_provider: ATSProvider | string
  target_url: string
  status: AutofillSessionStatus | string
  normalized_payload: Record<string, unknown>
  missing_fields: string[]
  diagnostic_metadata: Record<string, unknown>
  expires_at: string
  created_at: string
  updated_at: string
  form_detected?: boolean | null
  page_title?: string | null
  inspected_at?: string | null
  detected_fields?: DetectedFormField[]
  field_mappings?: FieldMappingItem[]
  missing_required_fields?: MissingFieldItem[]
  uncertain_mappings?: FieldMappingItem[]
  preview?: AutofillPreviewSummary | null
}

export interface AutofillPreviewResponse {
  session_id: string
  opportunity_id: string
  ats_provider: string
  target_url: string
  page_url?: string | null
  page_title?: string | null
  status: string
  form_detected: boolean
  inspected_at?: string | null
  detected_fields: DetectedFormField[]
  field_mappings: FieldMappingItem[]
  uncertain_mappings: FieldMappingItem[]
  missing_required_fields: MissingFieldItem[]
  summary: AutofillPreviewSummary
  notes: string[]
  expires_at: string
}

export interface DetectedFieldsResponse {
  session_id: string
  ats_provider: string
  target_url: string
  status: string
  form_detected: boolean
  page_title?: string | null
  inspected_at?: string | null
  fields: DetectedFormField[]
  total: number
  notes: string[]
}

export interface FieldMappingsResponse {
  session_id: string
  ats_provider: string
  status: string
  inspected_at?: string | null
  mappings: FieldMappingItem[]
  uncertain_mappings: FieldMappingItem[]
  mapped_count: number
  uncertain_count: number
}

export interface MissingFieldsResponse {
  session_id: string
  status: string
  missing_required_fields: MissingFieldItem[]
  profile_missing_fields: string[]
  total_missing_required: number
}

export type FieldExecutionStatus =
  | 'filled'
  | 'verified'
  | 'skipped_missing_value'
  | 'skipped_uncertain_mapping'
  | 'skipped_existing_value'
  | 'skipped_unsupported'
  | 'failed'

export interface FieldExecutionResult {
  field_key: string
  label: string
  field_type: string
  mapping_source?: string | null
  status: FieldExecutionStatus | string
  reason?: string | null
  verified: boolean
}

export interface ResumeAttachmentResult {
  status:
    | 'attached_verified'
    | 'attached'
    | 'skipped_missing'
    | 'skipped_unsupported'
    | 'failed'
    | 'not_applicable'
    | string
  resume_id?: string | null
  filename?: string | null
  file_type?: string | null
  reason?: string | null
}

export interface ExecutionSummary {
  total_detected_fields: number
  filled_count: number
  verified_count: number
  skipped_count: number
  failed_count: number
  resume_attachment_status: string
  submitted: boolean
}

export interface AutofillExecuteRequest {
  overwrite_existing?: boolean
  force?: boolean
}

export interface AutofillExecutionResponse {
  session_id: string
  opportunity_id: string
  ats_provider: string
  target_url: string
  page_url?: string | null
  status: string
  executed_at?: string | null
  summary: ExecutionSummary
  resume_attachment: ResumeAttachmentResult
  field_results: FieldExecutionResult[]
  submitted: boolean
  notice: string
}

export interface ExecutionFieldResultsResponse {
  session_id: string
  status: string
  executed_at?: string | null
  total: number
  field_results: FieldExecutionResult[]
}

export interface ExecutionSummaryResponse {
  session_id: string
  status: string
  executed_at?: string | null
  summary: ExecutionSummary
  resume_attachment: ResumeAttachmentResult
  submitted: boolean
  notice: string
}
