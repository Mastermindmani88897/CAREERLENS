/**
 * TypeScript interfaces for Phase 27 External Application Autofill (Phases 27.2 - 27.6).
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
  reviewed_at?: string | null
  review_summary?: ReviewSummary | null
  questions?: ApplicationQuestion[]
  confirmation_state?: SubmissionConfirmationState | null
  verification_status?: SubmissionVerificationStatus | string | null
  confirmation_reference?: string | null
  submitted_at?: string | null
  linked_application_id?: string | null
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

export type QuestionType =
  | 'text'
  | 'long_answer'
  | 'yes_no'
  | 'single_choice'
  | 'multiple_choice'
  | 'numeric'
  | 'date'

export type QuestionCategory =
  | 'candidate_profile_information'
  | 'education'
  | 'work_experience'
  | 'technical_skills'
  | 'behavioral_questions'
  | 'motivation_and_company_interest'
  | 'salary_and_compensation'
  | 'availability_and_notice_period'
  | 'work_authorization'
  | 'relocation'
  | 'other_job_specific_questions'

export interface UnansweredRequiredQuestion {
  field_key: string
  question_text: string
  question_type: string
  question_category: string
}

export interface ApplicationQuestion {
  field_key: string
  question_text: string
  field_type: string
  question_type: QuestionType | string
  question_category: QuestionCategory | string
  required: boolean
  description?: string | null
  placeholder?: string | null
  options: FieldOption[]
  mapping_status: string
  candidate_source?: string | null
  suggested_answer?: unknown
  suggestion_source: 'candidate_profile' | 'resume' | 'none' | string
  is_ai_generated: boolean
  is_uncertain: boolean
  suggestion_reason?: string | null
  answer?: unknown
  answer_source: 'candidate_provided' | 'profile_suggested' | 'none' | string
  confirmed: boolean
  updated_at?: string | null
}

export interface ReviewSummary {
  total_questions: number
  required_questions_count: number
  answered_count: number
  confirmed_count: number
  unanswered_required_count: number
  unanswered_required_questions: UnansweredRequiredQuestion[]
  all_required_answered: boolean
  all_required_confirmed: boolean
  ready_for_confirmation: boolean
  submitted: boolean
}

export interface ApplicationQuestionsResponse {
  session_id: string
  status: string
  questions: ApplicationQuestion[]
  summary: ReviewSummary
}

export interface SuggestedAnswerItem {
  field_key: string
  question_text: string
  question_type: string
  question_category: string
  required: boolean
  suggested_answer?: unknown
  suggestion_source: string
  is_ai_generated: boolean
  is_uncertain: boolean
  suggestion_reason?: string | null
  options: FieldOption[]
}

export interface SuggestedAnswersResponse {
  session_id: string
  status: string
  suggestions: SuggestedAnswerItem[]
  total_suggested: number
  uncertain_count: number
}

export interface AnswerSubmissionItem {
  field_key: string
  answer?: unknown
  confirmed?: boolean | null
}

export interface SaveAnswersRequest {
  answers: AnswerSubmissionItem[]
  confirm_all_provided?: boolean
}

export interface UpdateSingleAnswerRequest {
  answer?: unknown
  confirmed?: boolean | null
}

export interface ConfirmAnswersRequest {
  field_keys?: string[] | null
  confirm_all_answered?: boolean
}

export interface ReviewSummaryResponse {
  session_id: string
  opportunity_id: string
  ats_provider: string
  target_url: string
  status: string
  reviewed_at?: string | null
  draft_saved: boolean
  submitted: boolean
  notice: string
  summary: ReviewSummary
  questions: ApplicationQuestion[]
}

export type SubmissionVerificationStatus =
  | 'pending'
  | 'submitting'
  | 'submitted_verified'
  | 'submission_failed'
  | 'verification_pending'
  | 'manual_intervention_required'
  | 'submission_unknown'

export interface ReadinessCheckItem {
  check: string
  passed: boolean
  message: string
  severity: 'blocking' | 'warning' | string
}

export interface SubmissionReadinessResponse {
  session_id: string
  status: string
  ready: boolean
  checks: ReadinessCheckItem[]
  blocking_reasons: string[]
  warnings: string[]
  checked_at?: string | null
}

export interface SubmissionConfirmationState {
  confirmed: boolean
  confirmation_id?: string | null
  confirmed_at?: string | null
  confirmed_by_user_id?: string | null
  session_id?: string | null
  expires_at?: string | null
  confirmation_note?: string | null
  invalidated_reason?: string | null
}

export interface CandidateSubmissionSummary {
  full_name?: string | null
  email?: string | null
  phone?: string | null
  location?: string | null
  linkedin_url?: string | null
  github_url?: string | null
  portfolio_url?: string | null
  education_count: number
  experience_count: number
  skills_count: number
}

export interface RequiredFieldStatusItem {
  field_key: string
  label: string
  field_type: string
  populated: boolean
  confirmed: boolean
  source?: string | null
}

export interface ConfirmSubmissionRequest {
  acknowledge_external_submission: boolean
  reviewed_summary_acknowledged: boolean
  confirmation_note?: string | null
}

export interface ConfirmSubmissionResponse {
  session_id: string
  status: string
  confirmed: boolean
  confirmation_id: string
  confirmed_at: string
  confirmed_by_user_id: string
  expires_at: string
  notice: string
}

export interface SubmitApplicationRequest {
  confirmation_id?: string | null
}

export interface SubmissionResultResponse {
  session_id: string
  opportunity_id: string
  ats_provider: string
  target_url: string
  status: string
  verification_status: SubmissionVerificationStatus | string
  submitted_verified: boolean
  submitted_at?: string | null
  confirmation_reference?: string | null
  confirmation_url?: string | null
  application_id?: string | null
  evidence: string[]
  errors: string[]
  manual_intervention_reason?: string | null
  retry_allowed: boolean
  message: string
}

export interface SubmissionVerificationResponse {
  session_id: string
  opportunity_id: string
  status: string
  verification_status: SubmissionVerificationStatus | string
  submitted_verified: boolean
  submitted_at?: string | null
  confirmation_reference?: string | null
  confirmation_url?: string | null
  application_id?: string | null
  evidence: string[]
  errors: string[]
  manual_intervention_reason?: string | null
  retry_allowed: boolean
}

export interface FinalReviewResponse {
  session_id: string
  opportunity_id: string
  company: string
  job_title: string
  ats_provider: string
  application_url: string
  status: string
  external_submission_warning: string
  candidate_summary: CandidateSubmissionSummary
  resume_attachment: ResumeAttachmentResult
  required_fields: RequiredFieldStatusItem[]
  screening_answers: ApplicationQuestion[]
  readiness: SubmissionReadinessResponse
  confirmation: SubmissionConfirmationState
  submission?: SubmissionResultResponse | null
}

export interface ActiveSessionBrief {
  session_id: string
  opportunity_id: string
  opportunity_title?: string | null
  status: string
}

export interface AutofillCapabilitiesResponse {
  autofill_enabled: boolean
  worker_configured?: boolean
  polling_worker_online?: boolean
  worker_mode?: string
  browser_automation_available: boolean
  manual_preparation_available: boolean
  single_application_only?: boolean
  supported_ats_providers: string[]
  allowed_ats_domains: string[]
  active_session?: ActiveSessionBrief | null
  reason: string
}

export interface PreparationMissingField {
  field_key: string
  label: string
  category: string
  required: boolean
  hint: string
}

export interface ApplicationPreparationPacketResponse {
  session_id: string
  opportunity_id: string
  opportunity_title: string
  opportunity_company: string
  status: string
  ats_provider: string
  ats_supported: boolean
  browser_automation_available: boolean
  manual_continue_required: boolean
  guidance_message: string
  target_url: string
  normalized_payload: Record<string, unknown>
  missing_fields: string[]
  missing_mandatory_fields: PreparationMissingField[]
  saved_answers: Record<string, string>
  preparation_notes?: string | null
  resume_id?: string | null
  resume_filename?: string | null
  linked_application_id?: string | null
  linked_application_status?: string | null
  expires_at: string
  created_at: string
  updated_at: string
}

export interface AutofillSessionListResponse {
  items: AutofillSessionResponse[]
  total: number
}

export interface SingleApplicationStateResponse {
  session_id: string
  opportunity_id: string
  opportunity_title: string
  opportunity_company: string
  target_url: string
  portal_provider: string
  session_status: string
  workflow_stage: string
  browser_automation_available: boolean
  browser_automation_used: boolean
  manual_continue_required: boolean
  form_detected: boolean
  detected_fields: DetectedFormField[]
  field_mappings: FieldMappingItem[]
  missing_mandatory_fields: PreparationMissingField[]
  questions: ApplicationQuestion[]
  saved_answers: Record<string, string>
  execution_summary?: ExecutionSummary | null
  resume_attachment?: ResumeAttachmentResult | null
  resume_filename?: string | null
  linked_application_id?: string | null
  linked_application_status?: string | null
  verification_status?: string | null
  confirmation_reference?: string | null
  verification_evidence: string[]
  guidance_message: string
  worker_job_id?: string | null
  worker_job_status?: string | null
  worker_mode?: string | null
  expires_at: string
  updated_at: string
}
