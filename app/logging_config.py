"""Structured JSON logging with per-request trace_id, exc_info, and secret scrubbing."""
import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone

trace_id_ctx: ContextVar[str] = ContextVar("trace_id", default="-")

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_DB_URL_CREDS_RE = re.compile(r"(postgresql(?:\+\w+)?://[^:\s/]+:)([^@\s/]+)(@)", re.IGNORECASE)
_SECRET_RES = [
    re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,})\b"),
    re.compile(r"\b(tvly-[A-Za-z0-9\-_]{8,})\b"),
    re.compile(r"\b(sk-[A-Za-z0-9\-_]{12,})\b"),
    re.compile(r"\beyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\b"),
]
_SAFE_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9\-_]{1,64}$")


def sanitize_trace_id(raw: str | None, fallback: str) -> str:
    if raw and _SAFE_TRACE_ID_RE.match(raw):
        return raw
    return fallback


def scrub_secrets(text: str) -> str:
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", text)
    cleaned = _DB_URL_CREDS_RE.sub(r"\1[REDACTED]\3", cleaned)
    for pattern in _SECRET_RES:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": trace_id_ctx.get(),
            "message": scrub_secrets(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = scrub_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("scoutly")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
