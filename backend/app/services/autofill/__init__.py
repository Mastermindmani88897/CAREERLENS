"""
Phase 27 External Application Autofill package.
"""

from app.services.autofill.browser_manager import (
    BarrierCheckResult,
    BrowserPageSnapshot,
    SecureBrowserSession,
    detect_access_barriers,
    inspect_barrier_signals,
    open_secure_browser_session,
    validate_browser_request_url,
)
from app.services.autofill.exceptions import (
    AccessRestrictedError,
    AutofillDisabledError,
    AutofillError,
    AutofillSessionNotFoundError,
    AutofillStateError,
    BrowserAutomationError,
    CandidateProfileNotFoundError,
    FormInspectionError,
    InvalidURLError,
    OpportunityUnavailableError,
    ProhibitedDestinationError,
    ResumeNotFoundError,
    UnsupportedProviderError,
)
from app.services.autofill.field_mapper import (
    FieldMappingItem,
    FieldMappingResult,
    MissingFieldItem,
    map_form_fields_to_candidate,
)
from app.services.autofill.form_detector import (
    DetectedFormField,
    FieldLocatorStrategy,
    FieldOption,
    FormDetectionResult,
    detect_application_form_fields,
    extract_fields_from_raw_dom,
)
from app.services.autofill.payload_builder import (
    build_normalized_autofill_payload,
    derive_names,
)
from app.services.autofill.provider_detector import (
    ProviderDetectionResult,
    detect_ats_provider,
)
from app.services.autofill.session_service import (
    build_autofill_preview_response,
    build_detected_fields_response,
    build_field_mappings_response,
    build_missing_fields_response,
    cancel_autofill_session,
    get_autofill_session_by_id,
    inspect_autofill_session,
    prepare_autofill_session,
)
from app.services.autofill.url_validator import (
    is_prohibited_ip,
    resolve_hostname_ips,
    validate_external_application_url,
)

__all__ = [
    "AccessRestrictedError",
    "AutofillError",
    "AutofillDisabledError",
    "AutofillStateError",
    "BrowserAutomationError",
    "FormInspectionError",
    "InvalidURLError",
    "ProhibitedDestinationError",
    "UnsupportedProviderError",
    "OpportunityUnavailableError",
    "CandidateProfileNotFoundError",
    "ResumeNotFoundError",
    "AutofillSessionNotFoundError",
    "BarrierCheckResult",
    "BrowserPageSnapshot",
    "SecureBrowserSession",
    "detect_access_barriers",
    "inspect_barrier_signals",
    "open_secure_browser_session",
    "validate_browser_request_url",
    "DetectedFormField",
    "FieldLocatorStrategy",
    "FieldOption",
    "FormDetectionResult",
    "detect_application_form_fields",
    "extract_fields_from_raw_dom",
    "FieldMappingItem",
    "FieldMappingResult",
    "MissingFieldItem",
    "map_form_fields_to_candidate",
    "is_prohibited_ip",
    "resolve_hostname_ips",
    "validate_external_application_url",
    "ProviderDetectionResult",
    "detect_ats_provider",
    "derive_names",
    "build_normalized_autofill_payload",
    "prepare_autofill_session",
    "inspect_autofill_session",
    "get_autofill_session_by_id",
    "cancel_autofill_session",
    "build_detected_fields_response",
    "build_field_mappings_response",
    "build_missing_fields_response",
    "build_autofill_preview_response",
]
