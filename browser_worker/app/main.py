"""FastAPI application for the standalone CareerLens Playwright Browser Worker."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status

from .automation import ActiveApplicationConflictError, worker_session_manager
from .config import worker_settings
from .schemas import (
    WorkerFillRequest,
    WorkerFillResponse,
    WorkerInspectRequest,
    WorkerInspectResponse,
    WorkerVerifyPortalRequest,
    WorkerVerifyPortalResponse,
)
from .security import WorkerURLError, require_worker_auth


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await worker_session_manager.shutdown()


app = FastAPI(
    title="CareerLens Browser Automation Worker",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/health", tags=["health"])
def health() -> dict[str, object]:
    """Readiness probe reporting single-session browser state cleanly."""
    return {
        "status": "ok",
        "service": "careerlens-browser-worker",
        "headless": worker_settings.WORKER_HEADLESS,
        "active_session_id": worker_session_manager.get_active_session_id(),
        "auth_configured": bool(worker_settings.effective_secret),
    }


@app.post(
    "/worker/v1/sessions/{session_id}/inspect",
    response_model=WorkerInspectResponse,
    dependencies=[Depends(require_worker_auth)],
)
async def inspect_portal(session_id: str, payload: WorkerInspectRequest) -> WorkerInspectResponse:
    if payload.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Session ID mismatch.")
    try:
        return await worker_session_manager.inspect(payload)
    except ActiveApplicationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ValueError, WorkerURLError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.post(
    "/worker/v1/sessions/{session_id}/fill",
    response_model=WorkerFillResponse,
    dependencies=[Depends(require_worker_auth)],
)
async def fill_portal(session_id: str, payload: WorkerFillRequest) -> WorkerFillResponse:
    if payload.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Session ID mismatch.")
    try:
        return await worker_session_manager.fill(payload)
    except ActiveApplicationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except (ValueError, WorkerURLError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.post(
    "/worker/v1/sessions/{session_id}/verify-portal-submission",
    response_model=WorkerVerifyPortalResponse,
    dependencies=[Depends(require_worker_auth)],
)
async def verify_portal_submission(
    session_id: str, payload: WorkerVerifyPortalRequest
) -> WorkerVerifyPortalResponse:
    if payload.session_id != session_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Session ID mismatch.")
    try:
        return await worker_session_manager.verify_portal_submission(payload)
    except (ValueError, WorkerURLError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@app.delete(
    "/worker/v1/sessions/{session_id}",
    dependencies=[Depends(require_worker_auth)],
)
async def close_session(session_id: str) -> dict[str, object]:
    closed = await worker_session_manager.close_session(session_id)
    return {"session_id": session_id, "closed": closed}
