"""Scoutly FastAPI application entrypoint."""
import time
import uuid
from typing import List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import schemas, services
from app.auth import get_current_candidate, require_owner
from app.db import check_db_connection, get_db
from app.logging_config import configure_logging, sanitize_trace_id, trace_id_ctx
from app.models import Candidate
from app.rate_limit import delete_approval_rate_limiter, scout_rate_limiter

MAX_BODY_BYTES = 1024 * 1024  # 1 MB request body cap (SPEC.md budget)
logger = configure_logging()


class BodyLimitAndTraceMiddleware:
    """Pure ASGI middleware for sanitized X-Trace-Id logging and 1 MB body cap."""

    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_trace = headers.get(b"x-trace-id")
        decoded_trace = raw_trace.decode("latin-1") if raw_trace else None
        trace_id = sanitize_trace_id(decoded_trace, fallback=str(uuid.uuid4()))
        token = trace_id_ctx.set(trace_id)
        start = time.monotonic()
        response_status = 500

        try:
            raw_len = headers.get(b"content-length")
            if raw_len and raw_len.isdigit() and int(raw_len) > self.max_body_bytes:
                response_status = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
                resp = JSONResponse(
                    status_code=response_status,
                    content={"detail": "Request body exceeds 1 MB limit."},
                    headers={"X-Trace-Id": trace_id},
                )
                await resp(scope, receive, send)
                return

            chunks: list[bytes] = []
            received_bytes = 0
            more_body = True
            while more_body:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                if message["type"] != "http.request":
                    continue
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > self.max_body_bytes:
                    response_status = status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
                    resp = JSONResponse(
                        status_code=response_status,
                        content={"detail": "Request body exceeds 1 MB limit."},
                        headers={"X-Trace-Id": trace_id},
                    )
                    await resp(scope, receive, send)
                    return
                if chunk:
                    chunks.append(chunk)
                more_body = bool(message.get("more_body", False))

            full_body = b"".join(chunks)
            body_sent = False

            async def replay_receive() -> Message:
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": full_body, "more_body": False}
                return await receive()

            async def traced_send(message: Message) -> None:
                nonlocal response_status
                if message["type"] == "http.response.start":
                    response_status = message["status"]
                    msg_headers = list(message.get("headers", []))
                    msg_headers.append((b"x-trace-id", trace_id.encode("latin-1")))
                    message = {**message, "headers": msg_headers}
                await send(message)

            try:
                await self.app(scope, replay_receive, traced_send)
            except Exception:
                response_status = status.HTTP_500_INTERNAL_SERVER_ERROR
                logger.exception("Unhandled error on %s %s", scope["method"], scope["path"])
                resp = JSONResponse(
                    status_code=response_status,
                    content={"detail": "Internal server error."},
                    headers={"X-Trace-Id": trace_id},
                )
                await resp(scope, receive, send)
        finally:
            elapsed_ms = (time.monotonic() - start) * 1000
            logger.info("%s %s -> %s (%.1fms)", scope["method"], scope["path"], response_status, elapsed_ms)
            trace_id_ctx.reset(token)


app = FastAPI(
    title="Scoutly API",
    description="B2C AI Job Finder powered by FastAPI, PostgreSQL, Alembic, and LangGraph.",
    version="1.0.0",
)
app.add_middleware(BodyLimitAndTraceMiddleware, max_body_bytes=MAX_BODY_BYTES)


@app.get("/healthz", tags=["System"])
def healthz():
    return {"status": "ok", "service": "scoutly-api"}


@app.get("/readyz", tags=["System"])
def readyz():
    if not check_db_connection():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )
    return {"status": "ready", "database": "ok"}


@app.post(
    "/auth/signup",
    response_model=schemas.CandidateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Auth"],
)
def signup(payload: schemas.CandidateSignup, db: Session = Depends(get_db)):
    return services.signup_candidate(db, payload)


@app.post(
    "/auth/login",
    response_model=schemas.TokenResponse,
    tags=["Auth"],
)
def login(payload: schemas.LoginRequest, db: Session = Depends(get_db)):
    return services.authenticate_candidate(db, payload)


@app.get(
    "/candidates/{candidate_id}",
    response_model=schemas.CandidateResponse,
    tags=["Candidates"],
)
def get_candidate(
    candidate_id: int,
    current_candidate: Candidate = Depends(get_current_candidate),
):
    return require_owner(current_candidate, candidate_id)


@app.patch(
    "/candidates/{candidate_id}",
    response_model=schemas.CandidateResponse,
    tags=["Candidates"],
)
def update_candidate(
    candidate_id: int,
    payload: schemas.CandidateUpdate,
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    return services.update_candidate(db, owner, payload)


@app.post(
    "/candidates/{candidate_id}/delete-approval",
    response_model=schemas.DeleteApprovalResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Candidates"],
)
def create_delete_approval(
    candidate_id: int,
    current_candidate: Candidate = Depends(get_current_candidate),
):
    owner = require_owner(current_candidate, candidate_id)
    delete_approval_rate_limiter.enforce(owner.id)
    approval_id = services.grant_candidate_delete_approval(owner)
    return schemas.DeleteApprovalResponse(approval_id=approval_id, candidate_id=owner.id)


@app.delete(
    "/candidates/{candidate_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Candidates"],
)
def delete_candidate(
    candidate_id: int,
    x_approval_id: Optional[str] = Header(default=None, alias="X-Approval-Id"),
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    services.delete_candidate_guarded(db, owner, x_approval_id)


@app.post(
    "/candidates/{candidate_id}/scout",
    response_model=schemas.AgentScoutResponse,
    tags=["AI Job Agent"],
)
def scout_jobs(
    candidate_id: int,
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    scout_rate_limiter.enforce(owner.id)
    return services.run_job_scout_for_candidate(db, owner)


@app.get(
    "/candidates/{candidate_id}/jobs",
    response_model=List[schemas.JobMatchResponse],
    tags=["Job Matches"],
)
def list_jobs(
    candidate_id: int,
    status_filter: Optional[schemas.JobStatus] = Query(default=None, alias="status"),
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    return services.list_candidate_jobs(db, owner.id, status_filter=status_filter)


@app.patch(
    "/candidates/{candidate_id}/jobs/{job_id}/status",
    response_model=schemas.JobMatchResponse,
    tags=["Job Matches"],
)
def update_job_status(
    candidate_id: int,
    job_id: int,
    payload: schemas.JobMatchStatusUpdate,
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    return services.update_job_status(db, owner.id, job_id, payload.status)


@app.delete(
    "/candidates/{candidate_id}/jobs/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Job Matches"],
)
def delete_job(
    candidate_id: int,
    job_id: int,
    current_candidate: Candidate = Depends(get_current_candidate),
    db: Session = Depends(get_db),
):
    owner = require_owner(current_candidate, candidate_id)
    services.delete_job_match(db, owner.id, job_id)
