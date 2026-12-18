"""Authenticated Outbound Worker-Polling Bridge Endpoints (Phase 37)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.schemas.worker_bridge import (
    WorkerClaimRequest,
    WorkerClaimResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerJobHeartbeatRequest,
    WorkerJobHeartbeatResponse,
    WorkerJobResultRequest,
    WorkerJobResultResponse,
)
from app.services.autofill.worker_bridge_service import (
    claim_next_worker_job,
    record_worker_heartbeat,
    renew_worker_job_lease,
    require_worker_bridge_secret,
    submit_worker_job_result,
)

router = APIRouter()
_worker_bearer = HTTPBearer(auto_error=False)


def _verify_worker_auth(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(_worker_bearer)],
) -> None:
    token = auth.credentials if (auth and auth.scheme.lower() == "bearer") else None
    require_worker_bridge_secret(token)


@router.post(
    "/heartbeat",
    response_model=WorkerHeartbeatResponse,
    dependencies=[Depends(_verify_worker_auth)],
    summary="Register or update outbound polling browser worker presence",
)
async def worker_heartbeat_endpoint(
    payload: WorkerHeartbeatRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> WorkerHeartbeatResponse:
    return await record_worker_heartbeat(db, payload)


@router.post(
    "/jobs/claim",
    response_model=WorkerClaimResponse,
    dependencies=[Depends(_verify_worker_auth)],
    summary="Atomically claim at most one active single-opportunity automation job",
)
async def worker_claim_job_endpoint(
    payload: WorkerClaimRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> WorkerClaimResponse:
    return await claim_next_worker_job(db, payload)


@router.post(
    "/jobs/{job_id}/heartbeat",
    response_model=WorkerJobHeartbeatResponse,
    dependencies=[Depends(_verify_worker_auth)],
    summary="Renew lease for an actively running single-opportunity worker job",
)
async def worker_job_heartbeat_endpoint(
    job_id: uuid.UUID,
    payload: WorkerJobHeartbeatRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> WorkerJobHeartbeatResponse:
    return await renew_worker_job_lease(db, job_id=job_id, req=payload)


@router.post(
    "/jobs/{job_id}/result",
    response_model=WorkerJobResultResponse,
    dependencies=[Depends(_verify_worker_auth)],
    summary="Deliver execution or verification result under fenced job lease token",
)
async def worker_job_result_endpoint(
    job_id: uuid.UUID,
    payload: WorkerJobResultRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> WorkerJobResultResponse:
    return await submit_worker_job_result(db, job_id=job_id, req=payload)
