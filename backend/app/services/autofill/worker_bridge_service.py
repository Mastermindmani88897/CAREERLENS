"""
Outbound Worker-Polling Bridge Service (Phase 37).

Manages worker registration/heartbeats, atomic SKIP LOCKED single-job claiming,
fenced leases (lease_token + lease_expires_at), safe non-retryable verification
expiry, and claim-time retrieval of authorized fields and base64 resume bytes.
"""

from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.models.autofill import AutofillSession, AutofillWorker, AutofillWorkerJob
from app.models.candidate import Resume
from app.models.enums import (
    AutofillSessionStatus,
    WorkerJobStatus,
    WorkerJobType,
    WorkerStatus,
)
from app.schemas.worker_bridge import (
    WorkerClaimedJobPayload,
    WorkerClaimRequest,
    WorkerClaimResponse,
    WorkerHeartbeatRequest,
    WorkerHeartbeatResponse,
    WorkerJobHeartbeatRequest,
    WorkerJobHeartbeatResponse,
    WorkerJobResultRequest,
    WorkerJobResultResponse,
)
from app.services.autofill.exceptions import (
    AutofillStateError,
    BrowserAutomationError,
    InvalidURLError,
    ProhibitedDestinationError,
    UnsupportedProviderError,
)
from app.services.autofill.field_mapper import map_form_fields_to_candidate
from app.services.autofill.question_service import compute_review_status
from app.services.autofill.submission_service import SubmissionVerificationStatus
from app.services.autofill.url_validator import validate_external_application_url
from app.services.autofill.worker_client import read_authorized_resume_base64
from app.services.autofill.worker_outcome_helper import (
    apply_worker_fill_result,
    apply_worker_inspection_result,
    apply_worker_verify_result,
    build_detected_objects,
    build_worker_fill_items,
)

logger = get_logger("autofill.worker_bridge")

_ACTIVE_JOB_STATUSES = (
    WorkerJobStatus.QUEUED.value,
    WorkerJobStatus.CLAIMED.value,
    WorkerJobStatus.RUNNING.value,
)
_RUNNING_JOB_STATUSES = (
    WorkerJobStatus.CLAIMED.value,
    WorkerJobStatus.RUNNING.value,
)
_TERMINAL_SESSION_STATUSES = (
    AutofillSessionStatus.CANCELLED.value,
    AutofillSessionStatus.SUBMITTED_VERIFIED.value,
    AutofillSessionStatus.SUBMISSION_UNCERTAIN.value,
)


def require_worker_bridge_secret(raw_bearer_token: str | None) -> None:
    """Enforce constant-time Bearer secret verification for outbound worker polling."""
    expected = (settings.AUTOFILL_WORKER_SECRET or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Browser worker bridge secret is not configured on backend.",
        )
    if not raw_bearer_token or not raw_bearer_token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing worker Bearer authorization.",
        )
    if not hmac.compare_digest(raw_bearer_token.strip(), expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid worker Bearer credentials.",
        )


def _heartbeat_cutoff(now: datetime | None = None) -> datetime:
    ref = now or datetime.now(UTC)
    ttl = max(15, int(settings.AUTOFILL_WORKER_HEARTBEAT_TTL_SECONDS))
    return ref - timedelta(seconds=ttl)


async def is_polling_worker_online(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> bool:
    """Return True strictly when polling is enabled and a worker checked in within TTL."""
    if not settings.AUTOFILL_WORKER_POLLING_ENABLED:
        return False
    cutoff = _heartbeat_cutoff(now)
    stmt = select(
        exists().where(
            AutofillWorker.last_seen_at > cutoff,
            AutofillWorker.status != WorkerStatus.OFFLINE.value,
        )
    )
    return bool((await db.execute(stmt)).scalar())


async def get_active_session_worker_job(
    db: AsyncSession,
    session_id: uuid.UUID,
) -> AutofillWorkerJob | None:
    """Return latest active (or most recent) worker job for UI status reporting."""
    stmt = (
        select(AutofillWorkerJob)
        .where(AutofillWorkerJob.session_id == session_id)
        .order_by(AutofillWorkerJob.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def _upsert_worker(
    db: AsyncSession,
    *,
    worker_name: str,
    worker_status: str | None = None,
    active_session_id: uuid.UUID | None = None,
    update_active_session: bool = False,
    capabilities: dict[str, Any] | None = None,
    now: datetime,
) -> AutofillWorker:
    stmt = select(AutofillWorker).where(AutofillWorker.worker_name == worker_name)
    worker = (await db.execute(stmt)).scalar_one_or_none()
    if worker is None:
        worker = AutofillWorker(
            worker_name=worker_name,
            status=worker_status or WorkerStatus.IDLE.value,
            active_session_id=active_session_id,
            capabilities=dict(capabilities or {}),
            last_seen_at=now,
        )
        db.add(worker)
        await db.flush()
    else:
        worker.last_seen_at = now
        if worker_status is not None:
            worker.status = worker_status
        if update_active_session:
            worker.active_session_id = active_session_id
        if capabilities is not None:
            worker.capabilities = dict(capabilities)
        worker.updated_at = now
        await db.flush()
    return worker


async def reclaim_stale_and_expired_jobs(
    db: AsyncSession,
    *,
    now: datetime | None = None,
) -> None:
    """
    Reclaim expired queued jobs and stale leased jobs safely.
    CRITICAL: VERIFY_PORTAL_SUBMISSION jobs NEVER auto-retry; expired leases
    transition their session to SUBMISSION_UNCERTAIN safely.
    """
    ref = now or datetime.now(UTC)

    # 1. Unclaimed queued jobs past their window -> EXPIRED
    await db.execute(
        update(AutofillWorkerJob)
        .where(
            AutofillWorkerJob.status == WorkerJobStatus.QUEUED.value,
            AutofillWorkerJob.expires_at <= ref,
        )
        .values(
            status=WorkerJobStatus.EXPIRED.value,
            error_message="Queued worker job expired before claim.",
            updated_at=ref,
        )
    )

    # 2. Claimed/running jobs whose lease expired (worker crash/sleep/timeout)
    stale_stmt = select(AutofillWorkerJob).where(
        AutofillWorkerJob.status.in_(_RUNNING_JOB_STATUSES),
        AutofillWorkerJob.lease_expires_at.is_not(None),
        AutofillWorkerJob.lease_expires_at <= ref,
    )
    stale_jobs = list((await db.execute(stale_stmt)).scalars().all())
    for job in stale_jobs:
        # Mandatory Correction #5: never auto-retry uncertain/verify or close jobs
        non_retryable = job.job_type in (
            WorkerJobType.VERIFY_PORTAL_SUBMISSION.value,
            WorkerJobType.CLOSE_SESSION.value,
        )
        if non_retryable or job.expires_at <= ref or job.attempt_count >= job.max_attempts:
            job.status = WorkerJobStatus.EXPIRED.value
            job.lease_token = None
            job.lease_expires_at = None
            job.error_message = "Worker lease expired or interrupted before completion."
            job.updated_at = ref
            if job.job_type == WorkerJobType.VERIFY_PORTAL_SUBMISSION.value:
                sess = (
                    await db.execute(
                        select(AutofillSession).where(AutofillSession.id == job.session_id)
                    )
                ).scalar_one_or_none()
                if sess is not None and sess.status not in _TERMINAL_SESSION_STATUSES:
                    diag = dict(sess.diagnostic_metadata or {})
                    raw_sub = diag.get("submission")
                    sub = dict(raw_sub) if isinstance(raw_sub, dict) else {}
                    sub["verification_status"] = (
                        SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value
                    )
                    sub["submitted_verified"] = False
                    sub["message"] = (
                        "Verification timed out or worker disconnected before reading portal state."
                    )
                    diag["submission"] = sub
                    sess.diagnostic_metadata = diag
                    sess.status = AutofillSessionStatus.SUBMISSION_UNCERTAIN.value
                    sess.updated_at = ref
        else:
            job.status = WorkerJobStatus.QUEUED.value
            job.worker_id = None
            job.lease_token = None
            job.lease_expires_at = None
            job.error_message = "Previous worker lease expired; job re-queued."
            job.updated_at = ref


async def enqueue_worker_job(
    db: AsyncSession,
    *,
    session: AutofillSession,
    job_type: str,
    request_payload: dict[str, Any] | None = None,
    pinned_worker_id: uuid.UUID | None = None,
    ttl_seconds: int = 300,
) -> AutofillWorkerJob:
    """
    Create a durable non-PII command job for outbound worker polling.
    Enforces at most 1 active job per AutofillSession.
    """
    now = datetime.now(UTC)
    await reclaim_stale_and_expired_jobs(db, now=now)

    existing = (
        await db.execute(
            select(AutofillWorkerJob).where(
                AutofillWorkerJob.session_id == session.id,
                AutofillWorkerJob.status.in_(_ACTIVE_JOB_STATUSES),
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        if job_type == WorkerJobType.CLOSE_SESSION.value:
            existing.status = WorkerJobStatus.CANCELLED.value
            existing.lease_token = None
            existing.error_message = "Superseded by session cancellation."
            existing.updated_at = now
            await db.flush()
        elif existing.job_type == job_type:
            return existing
        else:
            raise AutofillStateError(
                f"Another browser automation task ('{existing.job_type}') is currently in progress."
            )

    if pinned_worker_id is None and job_type != WorkerJobType.INSPECT_PORTAL.value:
        # Pin follow-up commands to whichever worker ran this session cleanly if recorded
        diag = session.diagnostic_metadata or {}
        worker_meta = diag.get("worker") if isinstance(diag.get("worker"), dict) else {}
        raw_wid = worker_meta.get("pinned_worker_id")
        if raw_wid:
            try:
                pinned_worker_id = uuid.UUID(str(raw_wid))
            except ValueError:
                pinned_worker_id = None

    max_attempts = (
        1
        if job_type
        in (WorkerJobType.VERIFY_PORTAL_SUBMISSION.value, WorkerJobType.CLOSE_SESSION.value)
        else 2
    )
    expires_at = min(session.expires_at, now + timedelta(seconds=max(60, ttl_seconds)))
    if expires_at <= now:
        raise AutofillStateError("Autofill session has expired before job dispatch.")

    job = AutofillWorkerJob(
        session_id=session.id,
        pinned_worker_id=pinned_worker_id,
        job_type=job_type,
        status=WorkerJobStatus.QUEUED.value,
        # Strictly command parameters only: zero candidate PII or resume binaries persisted!
        request_payload=dict(request_payload or {}),
        expires_at=expires_at,
        attempt_count=0,
        max_attempts=max_attempts,
    )
    db.add(job)
    await db.flush()
    logger.info(
        "[worker.bridge] Enqueued job %s (%s) for session %s",
        job.id,
        job.job_type,
        session.id,
    )
    return job


async def cancel_active_jobs_for_session(
    db: AsyncSession,
    *,
    session: AutofillSession,
) -> None:
    """Cancel pending queued jobs cleanly on session cancellation."""
    now = datetime.now(UTC)
    await db.execute(
        update(AutofillWorkerJob)
        .where(
            AutofillWorkerJob.session_id == session.id,
            AutofillWorkerJob.status == WorkerJobStatus.QUEUED.value,
        )
        .values(
            status=WorkerJobStatus.CANCELLED.value,
            error_message="Cancelled by candidate.",
            updated_at=now,
        )
    )


async def record_worker_heartbeat(
    db: AsyncSession,
    req: WorkerHeartbeatRequest,
) -> WorkerHeartbeatResponse:
    now = datetime.now(UTC)
    await reclaim_stale_and_expired_jobs(db, now=now)
    worker = await _upsert_worker(
        db,
        worker_name=req.worker_name,
        worker_status=req.status,
        active_session_id=req.active_session_id,
        update_active_session=True,
        capabilities=req.capabilities,
        now=now,
    )
    has_queued = bool(
        (
            await db.execute(
                select(
                    exists().where(
                        AutofillWorkerJob.status == WorkerJobStatus.QUEUED.value,
                        AutofillWorkerJob.expires_at > now,
                    )
                )
            )
        ).scalar()
    )
    poll_after = 2 if (has_queued or req.active_session_id is not None) else 10
    await db.commit()
    return WorkerHeartbeatResponse(
        worker_id=worker.id,
        worker_name=worker.worker_name,
        status=worker.status,
        poll_after_seconds=poll_after,
        server_time=now,
    )


async def _build_claim_payload(
    db: AsyncSession,
    job: AutofillWorkerJob,
    session: AutofillSession,
) -> WorkerClaimedJobPayload:
    """Assemble transient claim payload (fields & authorized resume) strictly at claim time."""
    req_meta = dict(job.request_payload or {})
    allow_direct = bool(req_meta.get("allow_direct_career", True))
    try:
        canonical_url, _ = validate_external_application_url(
            session.target_url,
            resolve_dns=False,
            require_allowlisted_domain=not allow_direct,
            allow_http=False,
        )
    except (InvalidURLError, ProhibitedDestinationError, UnsupportedProviderError) as exc:
        raise BrowserAutomationError(f"Portal URL failed claim-time validation: {exc}") from exc

    diag = dict(session.diagnostic_metadata or {})
    insp = diag.get("inspection") if isinstance(diag.get("inspection"), dict) else {}
    prep = diag.get("preparation") if isinstance(diag.get("preparation"), dict) else {}
    saved_answers = {
        str(k): str(v) for k, v in (prep.get("saved_answers") or {}).items() if str(v).strip()
    }
    raw_fields = list(insp.get("detected_fields") or [])
    mappings = list(insp.get("field_mappings") or [])

    fields: list[dict[str, Any]] = []
    resume_payload: dict[str, Any] | None = None
    resume_unavailable_reason: str | None = None

    if job.job_type in (WorkerJobType.FILL_PORTAL.value, WorkerJobType.APPLY_ANSWERS.value):
        fields = build_worker_fill_items(raw_fields, mappings, saved_answers)

    if job.job_type == WorkerJobType.FILL_PORTAL.value and session.resume_id is not None:
        resume = (
            await db.execute(select(Resume).where(Resume.id == session.resume_id))
        ).scalar_one_or_none()
        if resume is not None:
            try:
                fname, ftype, b64 = read_authorized_resume_base64(resume)
                file_flds = [f for f in raw_fields if f.get("field_type") == "file"]
                resume_flds = [
                    f
                    for f in file_flds
                    if "cover"
                    not in (
                        f"{f.get('label') or ''} "
                        f"{f.get('name_attr') or ''} "
                        f"{f.get('id_attr') or ''}"
                    ).lower()
                ]
                chosen_file = resume_flds[0] if resume_flds else None
                resume_payload = {
                    "filename": fname,
                    "file_type": ftype,
                    "content_base64": b64,
                    "field_key": chosen_file.get("field_key") if chosen_file else None,
                    "locator_strategies": (
                        list(chosen_file.get("locator_strategies") or []) if chosen_file else []
                    ),
                }
            except BrowserAutomationError as exc:
                resume_payload = None
                resume_unavailable_reason = exc.message
        else:
            resume_unavailable_reason = "Authorized resume record could not be found."

    return WorkerClaimedJobPayload(
        job_id=job.id,
        lease_token=job.lease_token,
        lease_expires_at=job.lease_expires_at,
        expires_at=job.expires_at,
        job_type=job.job_type,
        session_id=session.id,
        target_url=canonical_url,
        portal_provider=session.ats_provider,
        open_interactive=bool(req_meta.get("open_interactive", True)),
        keep_browser_open=bool(req_meta.get("keep_browser_open", True)),
        wait_seconds=float(req_meta.get("wait_seconds", 1.5)),
        fields=fields,
        resume=resume_payload,
        resume_unavailable_reason=resume_unavailable_reason,
    )


async def claim_next_worker_job(
    db: AsyncSession,
    req: WorkerClaimRequest,
) -> WorkerClaimResponse:
    """
    Atomically claim at most one eligible job using PostgreSQL SKIP LOCKED.
    Returns HTTP 200 with {"job": null} when no eligible job exists.
    Enforces single-active-application lock per worker and pinned tab affinity.
    """
    now = datetime.now(UTC)
    await reclaim_stale_and_expired_jobs(db, now=now)
    worker = await _upsert_worker(
        db,
        worker_name=req.worker_name,
        worker_status=WorkerStatus.BUSY.value if req.active_session_id else WorkerStatus.IDLE.value,
        active_session_id=req.active_session_id,
        update_active_session=True,
        now=now,
    )

    # Worker already running an active DB lease cannot claim a second job simultaneously
    running_existing = (
        await db.execute(
            select(AutofillWorkerJob.id).where(
                AutofillWorkerJob.worker_id == worker.id,
                AutofillWorkerJob.status.in_(_RUNNING_JOB_STATUSES),
            )
        )
    ).scalar_one_or_none()
    if running_existing is not None:
        await db.commit()
        return WorkerClaimResponse(job=None, poll_after_seconds=2)

    stmt = (
        select(AutofillWorkerJob, AutofillSession)
        .join(AutofillSession, AutofillWorkerJob.session_id == AutofillSession.id)
        .where(
            AutofillWorkerJob.status == WorkerJobStatus.QUEUED.value,
            AutofillWorkerJob.expires_at > now,
            AutofillSession.expires_at > now,
            or_(
                AutofillSession.status.notin_(_TERMINAL_SESSION_STATUSES),
                AutofillWorkerJob.job_type == WorkerJobType.CLOSE_SESSION.value,
            ),
            or_(
                AutofillWorkerJob.pinned_worker_id.is_(None),
                AutofillWorkerJob.pinned_worker_id == worker.id,
            ),
        )
        .order_by(AutofillWorkerJob.created_at.asc())
        .with_for_update(of=AutofillWorkerJob, skip_locked=True)
        .limit(5)
    )

    rows = (await db.execute(stmt)).all()
    chosen_job: AutofillWorkerJob | None = None
    chosen_sess: AutofillSession | None = None
    for job_row, sess_row in rows:
        # Strict single-active-application guard on the worker:
        # if worker already holds an open browser tab, ONLY allow follow-ups on THAT session.
        if req.active_session_id is not None and req.active_session_id != sess_row.id:
            continue
        chosen_job = job_row
        chosen_sess = sess_row
        break

    if chosen_job is None or chosen_sess is None:
        await db.commit()
        poll = 2 if req.active_session_id is not None else 10
        return WorkerClaimResponse(job=None, poll_after_seconds=poll)

    lease_ttl = max(20, int(settings.AUTOFILL_WORKER_JOB_LEASE_SECONDS))
    chosen_job.status = WorkerJobStatus.CLAIMED.value
    chosen_job.worker_id = worker.id
    chosen_job.lease_token = uuid.uuid4()
    chosen_job.lease_expires_at = now + timedelta(seconds=lease_ttl)
    chosen_job.attempt_count += 1
    chosen_job.updated_at = now

    try:
        payload = await _build_claim_payload(db, chosen_job, chosen_sess)
    except BrowserAutomationError as exc:
        chosen_job.status = WorkerJobStatus.FAILED.value
        chosen_job.lease_token = None
        chosen_job.lease_expires_at = None
        chosen_job.error_message = str(exc)
        await db.commit()
        return WorkerClaimResponse(job=None, poll_after_seconds=5)

    worker.status = WorkerStatus.BUSY.value
    worker.active_session_id = chosen_sess.id
    worker.updated_at = now
    await db.commit()
    logger.info(
        "[worker.bridge] Claimed job %s (%s) by worker %s",
        chosen_job.id,
        chosen_job.job_type,
        worker.id,
    )
    return WorkerClaimResponse(job=payload, poll_after_seconds=2)


async def renew_worker_job_lease(
    db: AsyncSession,
    *,
    job_id: uuid.UUID,
    req: WorkerJobHeartbeatRequest,
) -> WorkerJobHeartbeatResponse:
    now = datetime.now(UTC)
    stmt = (
        select(AutofillWorkerJob, AutofillWorker, AutofillSession)
        .join(AutofillWorker, AutofillWorkerJob.worker_id == AutofillWorker.id)
        .join(AutofillSession, AutofillWorkerJob.session_id == AutofillSession.id)
        .where(
            AutofillWorkerJob.id == job_id,
            AutofillWorker.worker_name == req.worker_name,
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Worker job not found.")

    job, worker, session = row
    if (
        job.status not in _RUNNING_JOB_STATUSES
        or job.lease_token != req.lease_token
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Job lease is expired, invalid, or no longer owned by this worker.",
        )

    lease_ttl = max(20, int(settings.AUTOFILL_WORKER_JOB_LEASE_SECONDS))
    new_exp = now + timedelta(seconds=lease_ttl)
    job.status = WorkerJobStatus.RUNNING.value
    job.lease_expires_at = new_exp
    job.updated_at = now
    worker.last_seen_at = now
    worker.updated_at = now
    should_abort = session.status == AutofillSessionStatus.CANCELLED.value
    await db.commit()
    return WorkerJobHeartbeatResponse(
        job_id=job.id,
        status=job.status,
        lease_expires_at=new_exp,
        should_abort=should_abort,
    )


async def submit_worker_job_result(
    db: AsyncSession,
    *,
    job_id: uuid.UUID,
    req: WorkerJobResultRequest,
) -> WorkerJobResultResponse:
    now = datetime.now(UTC)
    stmt = (
        select(AutofillWorkerJob, AutofillWorker, AutofillSession)
        .join(AutofillWorker, AutofillWorkerJob.worker_id == AutofillWorker.id)
        .join(AutofillSession, AutofillWorkerJob.session_id == AutofillSession.id)
        .where(
            AutofillWorkerJob.id == job_id,
            AutofillWorker.worker_name == req.worker_name,
        )
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Worker job not found.")

    job, worker, session = row
    if (
        job.status not in _RUNNING_JOB_STATUSES
        or job.lease_token != req.lease_token
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stale or invalid job lease rejected.",
        )

    next_poll = 10
    if not req.success:
        job.status = WorkerJobStatus.FAILED.value
        job.error_message = req.error_message or "Worker reported automation failure."
        if job.job_type == WorkerJobType.VERIFY_PORTAL_SUBMISSION.value:
            await apply_worker_verify_result(
                db,
                session,
                verify_res={
                    "verification_status": SubmissionVerificationStatus.SUBMISSION_UNKNOWN.value,
                    "submitted_verified": False,
                    "errors": [job.error_message],
                    "message": job.error_message,
                },
            )
        elif session.status not in _TERMINAL_SESSION_STATUSES:
            session.status = AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
            diag = dict(session.diagnostic_metadata or {})
            diag_insp = dict(diag.get("inspection") or {})
            diag_insp["error_summary"] = job.error_message
            diag["inspection"] = diag_insp
            session.diagnostic_metadata = diag
    else:
        if job.job_type == WorkerJobType.INSPECT_PORTAL.value:
            insp_res = dict(req.inspect_result or {})
            blocked, raw_fields, _, _ = apply_worker_inspection_result(session, insp_res=insp_res)
            diag = dict(session.diagnostic_metadata or {})
            diag["worker"] = {
                "pinned_worker_id": str(worker.id),
                "worker_name": worker.worker_name,
                "updated_at": now.isoformat(),
            }
            session.diagnostic_metadata = diag
            job.status = WorkerJobStatus.COMPLETED.value
            job.result_payload = {
                "form_detected": bool(insp_res.get("form_detected")),
                "blocked_by_barrier": blocked,
                "detected_count": len(raw_fields),
            }
            job.lease_token = None
            job.lease_expires_at = None
            await db.flush()
            if not blocked and session.status != AutofillSessionStatus.CANCELLED.value:
                req_meta = dict(job.request_payload or {})
                await enqueue_worker_job(
                    db,
                    session=session,
                    job_type=WorkerJobType.FILL_PORTAL.value,
                    request_payload={
                        "open_interactive": bool(req_meta.get("open_interactive", True)),
                        "keep_browser_open": bool(req_meta.get("open_interactive", True)),
                        "allow_direct_career": bool(req_meta.get("allow_direct_career", True)),
                    },
                    pinned_worker_id=worker.id,
                )
                next_poll = 0
        elif job.job_type in (WorkerJobType.FILL_PORTAL.value, WorkerJobType.APPLY_ANSWERS.value):
            fill_res = dict(req.fill_result or {})
            diag = dict(session.diagnostic_metadata or {})
            insp = diag.get("inspection") if isinstance(diag.get("inspection"), dict) else {}
            prep = diag.get("preparation") if isinstance(diag.get("preparation"), dict) else {}
            raw_fields = list(insp.get("detected_fields") or [])
            detected_objs = build_detected_objects(raw_fields)
            map_res = map_form_fields_to_candidate(detected_objs, session.normalized_payload or {})
            saved_answers = {
                str(k): str(v)
                for k, v in (prep.get("saved_answers") or {}).items()
                if str(v).strip()
            }
            resume = None
            if session.resume_id is not None:
                resume = (
                    await db.execute(select(Resume).where(Resume.id == session.resume_id))
                ).scalar_one_or_none()
            apply_worker_fill_result(
                session,
                resume=resume,
                raw_fields=raw_fields,
                detected_objs=detected_objs,
                map_res=map_res,
                fill_res=fill_res,
                saved_answers=saved_answers,
            )
            if job.job_type == WorkerJobType.APPLY_ANSWERS.value:
                rev = dict((session.diagnostic_metadata or {}).get("review") or {})
                unanswered = int((rev.get("summary") or {}).get("unanswered_required_count", 0))
                if not fill_res.get("blocked_by_barrier"):
                    session.status = (
                        AutofillSessionStatus.AWAITING_CANDIDATE_ACTION.value
                        if unanswered > 0
                        else AutofillSessionStatus.CANDIDATE_REVIEW.value
                    )
            field_results = list(fill_res.get("field_results") or [])
            filled_fields = [
                {
                    "field_key": fr.get("field_key"),
                    "label": fr.get("label"),
                    "mapping_source": fr.get("mapping_source"),
                    "status": fr.get("status"),
                }
                for fr in field_results
                if fr.get("status") in ("filled", "verified")
            ]
            skipped_fields = [
                {
                    "field_key": fr.get("field_key"),
                    "label": fr.get("label"),
                    "reason": fr.get("reason"),
                    "status": fr.get("status"),
                }
                for fr in field_results
                if str(fr.get("status") or "").startswith("skipped")
            ]
            failed_errors = [
                {
                    "field_key": fr.get("field_key"),
                    "label": fr.get("label"),
                    "reason": fr.get("reason"),
                }
                for fr in field_results
                if fr.get("status") == "failed"
            ]
            manual_input_required = [
                {
                    "field_key": m.field_key,
                    "label": m.label,
                    "reason": m.reason,
                }
                for m in (getattr(map_res, "missing_required_fields", None) or [])
                if m.field_key and not saved_answers.get(str(m.field_key), "").strip()
            ]
            resume_status_val = str(fill_res.get("resume_status") or "not_applicable")
            resume_reason_val = fill_res.get("resume_reason")
            if resume_status_val in ("failed", "skipped_unsupported", "skipped_missing"):
                failed_errors.append(
                    {
                        "field_key": "resume",
                        "label": "Resume Attachment",
                        "reason": resume_reason_val or f"Resume status: {resume_status_val}",
                    }
                )
            job.status = WorkerJobStatus.COMPLETED.value
            job.result_payload = {
                "filled_count": int(fill_res.get("filled_count", 0)),
                "verified_count": int(fill_res.get("verified_count", 0)),
                "resume_status": resume_status_val,
                "resume_reason": resume_reason_val,
                "filled_fields": filled_fields,
                "skipped_fields": skipped_fields,
                "manual_input_required": manual_input_required,
                "errors": failed_errors,
            }
        elif job.job_type == WorkerJobType.VERIFY_PORTAL_SUBMISSION.value:
            ver_res = dict(req.verify_result or {})
            await apply_worker_verify_result(db, session, verify_res=ver_res)
            if ver_res.get("session_closed"):
                worker.status = WorkerStatus.IDLE.value
                worker.active_session_id = None
            job.status = WorkerJobStatus.COMPLETED.value
            job.result_payload = {
                "verification_status": ver_res.get("verification_status"),
                "submitted_verified": bool(ver_res.get("submitted_verified")),
            }
        elif job.job_type == WorkerJobType.CLOSE_SESSION.value:
            worker.status = WorkerStatus.IDLE.value
            if worker.active_session_id == session.id:
                worker.active_session_id = None
            job.status = WorkerJobStatus.COMPLETED.value
            job.result_payload = dict(req.close_result or {"closed": True})
        else:
            job.status = WorkerJobStatus.FAILED.value
            job.error_message = f"Unsupported job type '{job.job_type}'."

    job.lease_token = None
    job.lease_expires_at = None
    job.updated_at = now
    session.updated_at = now
    worker.last_seen_at = now
    worker.updated_at = now
    await db.commit()
    logger.info(
        "[worker.bridge] Finalized job %s (%s) -> %s",
        job.id,
        job.job_type,
        job.status,
    )
    return WorkerJobResultResponse(
        job_id=job.id,
        session_id=session.id,
        status=job.status,
        accepted=True,
        next_poll_seconds=next_poll,
    )


def compute_review_missing_flag(session: AutofillSession) -> bool:
    rev = (session.diagnostic_metadata or {}).get("review") or {}
    questions = list(rev.get("questions") or [])
    if not questions:
        return False
    return int(compute_review_status(questions).get("unanswered_required_count", 0)) > 0
