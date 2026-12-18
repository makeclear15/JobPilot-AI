"""Centralized lightweight stdout logging with automatic secret redaction."""

import logging
import re
import sys
from typing import Optional

_SECRET_PATTERNS = [
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(bot)\d+:[A-Za-z0-9_-]{20,}"), r"\1[REDACTED]"),
    (re.compile(r"((?:api[_-]?key|token|password|secret)\s*[=:]\s*)['\"]?[^\s,;'\"]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"), "[REDACTED_KEY]"),
    (re.compile(r"(gsk_[0-9A-Za-z]{20,})"), "[REDACTED_KEY]"),
]


def redact_secrets(text: str) -> str:
    """Mask API keys, tokens, and passwords before writing to stdout."""
    masked = text
    for pattern, repl in _SECRET_PATTERNS:
        masked = pattern.sub(repl, masked)
    return masked


class _SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(redact_secrets(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: (redact_secrets(v) if isinstance(v, str) else v) for k, v in record.args.items()}
        return True


def configure_logging(app_env: str = "development", log_level: str = "") -> logging.Logger:
    """Configure single-handler stdout logging suitable for Render without duplicates."""
    resolved_name = (log_level or "").strip().upper()
    if resolved_name not in {"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL"}:
        resolved_name = "INFO"
    if app_env.strip().lower() == "production" and resolved_name == "DEBUG" and not log_level:
        resolved_name = "INFO"

    level = getattr(logging, resolved_name, logging.INFO)
    root = logging.getLogger("jobpilot")
    root.setLevel(level)
    root.propagate = False

    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%SZ",
            )
        )
        handler.addFilter(_SecretRedactingFilter())
        root.addHandler(handler)
    else:
        for h in root.handlers:
            h.setLevel(level)

    return root


def get_logger(module_name: str) -> logging.Logger:
    """Return a child logger under the centralized 'jobpilot' namespace."""
    clean = module_name.replace("app.", "")
    return logging.getLogger(f"jobpilot.{clean}")


def log_error(
    logger: logging.Logger,
    operation: str,
    exc: BaseException,
    *,
    context_id: Optional[str] = None,
    warn_only: bool = False,
) -> None:
    """Log an error or recoverable warning with operation and optional request/run ID."""
    cid = f" | id={context_id}" if context_id else ""
    msg = redact_secrets(f"op={operation}{cid} | error={type(exc).__name__}: {exc}")
    if warn_only:
        logger.warning(msg)
    else:
        logger.error(msg)
