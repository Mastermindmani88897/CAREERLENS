"""
External Application Autofill API Endpoints for Phase 27 (Phases 27.2 & 27.3).
Provides authenticated endpoints to prepare, inspect, preview, and cancel autofill sessions.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.db.session import get_db
from app.models.user import User
from app.schemas.autofill import (
    AutofillPrepareRequest,
    AutofillPreviewResponse,
    AutofillSessionResponse,
    DetectedFieldsResponse,
    FieldMappingsResponse,
    MissingFieldsResponse,
)
from app.services.autofill import (
    AccessRestrictedError,
    AutofillDisabledError,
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
    build_autofill_preview_response,
    build_detected_fields_response,
    build_field_mappings_response,
    build_missing_fields_response,
    cancel_autofill_session,
    get_autofill_session_by_id,
    inspect_autofill_session,
    prepare_autofill_session,
)

router = APIRouter()


@router.post(
    "/prepare",
    response_model=AutofillSessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Prepare an external application autofill session",
    description=(
        "Validates external opportunity application URL, detects supported ATS provider, "
        "maps verified candidate profile/resume data, and creates or refreshes an active "
        "autofill session."
    ),
)
async def prepare_session(
    payload: AutofillPrepareRequest,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AutofillSessionResponse:
    try:
        session = await prepare_autofill_session(db, current_user, payload)
        return AutofillSessionResponse.model_validate(session)
    except AutofillDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc
    except (CandidateProfileNotFoundError, ResumeNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except OpportunityUnavailableError as exc:
        if "not found" in exc.message.lower():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=exc.message,
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.message,
        ) from exc
    except (InvalidURLError, ProhibitedDestinationError, UnsupportedProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc


@router.post(
    "/{session_id}/inspect",
    response_model=AutofillPreviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Launch Playwright inspection and build autofill preview",
    description=(
        "Opens the validated Greenhouse or Lever application page in an isolated headless "
        "browser, detects form fields, maps verified candidate data, identifies missing "
        "and uncertain fields, and returns a structured preview without submitting."
    ),
)
async def inspect_session(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AutofillPreviewResponse:
    try:
        session = await inspect_autofill_session(db, session_id, current_user)
        return build_autofill_preview_response(session)
    except (AutofillDisabledError, BrowserAutomationError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except AutofillStateError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.message,
        ) from exc
    except (InvalidURLError, ProhibitedDestinationError, UnsupportedProviderError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=exc.message,
        ) from exc
    except (AccessRestrictedError, FormInspectionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.message,
        ) from exc


@router.get(
    "/{session_id}",
    response_model=AutofillSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve an autofill preparation session",
)
async def get_session(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AutofillSessionResponse:
    try:
        session = await get_autofill_session_by_id(db, session_id, current_user)
        return AutofillSessionResponse.model_validate(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc


@router.get(
    "/{session_id}/fields",
    response_model=DetectedFieldsResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve detected ATS form fields for an autofill session",
)
async def get_detected_fields(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> DetectedFieldsResponse:
    try:
        session = await get_autofill_session_by_id(db, session_id, current_user)
        return build_detected_fields_response(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc


@router.get(
    "/{session_id}/mappings",
    response_model=FieldMappingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve candidate-to-form field mappings and uncertain items",
)
async def get_field_mappings(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> FieldMappingsResponse:
    try:
        session = await get_autofill_session_by_id(db, session_id, current_user)
        return build_field_mappings_response(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc


@router.get(
    "/{session_id}/missing-fields",
    response_model=MissingFieldsResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve missing required form fields for an autofill session",
)
async def get_missing_fields(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> MissingFieldsResponse:
    try:
        session = await get_autofill_session_by_id(db, session_id, current_user)
        return build_missing_fields_response(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc


@router.get(
    "/{session_id}/preview",
    response_model=AutofillPreviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve structured autofill preview for an inspected session",
)
async def get_autofill_preview(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AutofillPreviewResponse:
    try:
        session = await get_autofill_session_by_id(db, session_id, current_user)
        return build_autofill_preview_response(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc


@router.post(
    "/{session_id}/cancel",
    response_model=AutofillSessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel an active autofill session",
)
async def cancel_session(
    session_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AutofillSessionResponse:
    try:
        session = await cancel_autofill_session(db, session_id, current_user)
        return AutofillSessionResponse.model_validate(session)
    except AutofillSessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except AutofillStateError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=exc.message,
        ) from exc
