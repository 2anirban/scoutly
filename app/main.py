"""Scoutly FastAPI application entrypoint."""
import time
import uuid

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.db import check_db_connection
from app.logging_config import configure_logging, trace_id_ctx

MAX_BODY_BYTES = 1024 * 1024  # 1 MB request body cap (SPEC.md budget)
logger = configure_logging()


class BodyLimitAndTraceMiddleware:
    """Pure ASGI middleware for X-Trace-Id logging and 1 MB body cap (avoids BaseHTTPMiddleware stream deadlocks)."""

    def __init__(self, app: ASGIApp, max_body_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        raw_trace = headers.get(b"x-trace-id")
        trace_id = raw_trace.decode("latin-1") if raw_trace else str(uuid.uuid4())
        token = trace_id_ctx.set(trace_id)
        start = time.monotonic()

        try:
            raw_len = headers.get(b"content-length")
            if raw_len and raw_len.isdigit() and int(raw_len) > self.max_body_bytes:
                resp = JSONResponse(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    content={"detail": "Request body exceeds 1 MB limit."},
                    headers={"X-Trace-Id": trace_id},
                )
                await resp(scope, receive, send)
                return

            received_bytes = 0
            response_status = 500
            body_too_large = False

            async def limited_receive() -> Message:
                nonlocal received_bytes, body_too_large
                message = await receive()
                if message["type"] == "http.request":
                    received_bytes += len(message.get("body", b""))
                    if received_bytes > self.max_body_bytes:
                        body_too_large = True
                        raise ValueError("body_too_large")
                return message

            async def traced_send(message: Message) -> None:
                nonlocal response_status
                if message["type"] == "http.response.start":
                    response_status = message["status"]
                    msg_headers = list(message.get("headers", []))
                    msg_headers.append((b"x-trace-id", trace_id.encode("latin-1")))
                    message = {**message, "headers": msg_headers}
                await send(message)

            try:
                await self.app(scope, limited_receive, traced_send)
            except ValueError as exc:
                if body_too_large and str(exc) == "body_too_large":
                    resp = JSONResponse(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        content={"detail": "Request body exceeds 1 MB limit."},
                        headers={"X-Trace-Id": trace_id},
                    )
                    await resp(scope, receive, send)
                    response_status = 413
                else:
                    raise

            elapsed_ms = (time.monotonic() - start) * 1000
            logger.info("%s %s -> %s (%.1fms)", scope["method"], scope["path"], response_status, elapsed_ms)
        finally:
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
