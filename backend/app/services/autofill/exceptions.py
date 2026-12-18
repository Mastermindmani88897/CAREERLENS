"""
Exceptions for Phase 27 External Application Autofill Engine.
"""

from __future__ import annotations


class AutofillError(Exception):
    """Base exception for all application autofill operations."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AutofillDisabledError(AutofillError):
    """Raised when the autofill feature is disabled via configuration."""


class InvalidURLError(AutofillError):
    """
    Raised when an external application URL is malformed, uses an unsafe scheme,
    or contains embedded credentials.
    """


class ProhibitedDestinationError(AutofillError):
    """Raised when a URL resolves to a private, loopback, link-local, or reserved IP address."""


class UnsupportedProviderError(AutofillError):
    """Raised when an external URL does not match any allowlisted ATS provider."""


class OpportunityUnavailableError(AutofillError):
    """
    Raised when an opportunity does not exist, is inactive, or lacks an external application URL.
    """


class CandidateProfileNotFoundError(AutofillError):
    """Raised when the authenticated user does not have an initialized candidate profile."""


class ResumeNotFoundError(AutofillError):
    """Raised when the requested resume does not exist or does not belong to the candidate."""


class AutofillSessionNotFoundError(AutofillError):
    """Raised when the requested autofill session is not found or not owned by the candidate."""


class AutofillStateError(AutofillError):
    """Raised when an autofill session is expired, cancelled, or in an incompatible state."""


class BrowserAutomationError(AutofillError):
    """Raised when Playwright browser startup or context lifecycle fails."""


class FormInspectionError(AutofillError):
    """Raised when navigating to or inspecting an external ATS form fails or times out."""


class AccessRestrictedError(AutofillError):
    """
    Raised when an external ATS page presents a CAPTCHA, authentication wall,
    or anti-bot challenge. CareerLens never attempts to bypass these restrictions.
    """


class AnswerValidationError(AutofillError):
    """Raised when candidate-provided answers fail type, option, or required validation."""

    def __init__(self, message: str, field_errors: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.field_errors = field_errors or {}


class SubmissionReadinessError(AutofillError):
    """Raised when final readiness validation blocks application confirmation or submission."""

    def __init__(
        self,
        message: str,
        blocking_reasons: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.blocking_reasons = blocking_reasons or []


class SubmissionConfirmationError(AutofillError):
    """Raised when explicit user confirmation is missing, unacknowledged, stale, or duplicated."""


class ActiveApplicationConflictError(AutofillStateError):
    """Raised when user already has an active external application open for another opportunity."""

    def __init__(
        self,
        message: str,
        *,
        active_session_id: str | None = None,
        active_opportunity_id: str | None = None,
        active_opportunity_title: str | None = None,
    ) -> None:
        super().__init__(message)
        self.active_session_id = active_session_id
        self.active_opportunity_id = active_opportunity_id
        self.active_opportunity_title = active_opportunity_title
