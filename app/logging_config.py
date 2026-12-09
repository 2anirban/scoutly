"""Structured JSON logging with per-request trace_id and secret scrubbing."""
import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone

trace_id_ctx: ContextVar[str] = ContextVar("trace_id", default="-")

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,})\b"),
    re.compile(r"\b(tvly-[A-Za-z0-9\-_]{8,})\b"),
    re.compile(r"\b(sk-[A-Za-z0-9\-_]{12,})\b"),
]


def scrub_secrets(text: str) -> str:
    cleaned = text
    cleaned = _SECRET_PATTERNS[0].sub(r"\1[REDACTED]", cleaned)
    for pattern in _SECRET_PATTERNS[1:]:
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
