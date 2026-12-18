"""Lightweight HTTP retry helper for temporary failures (429, 503, timeouts)."""

import time
from typing import Any, Callable, Optional

import httpx

from app.core.logging import get_logger

logger = get_logger("core.http_retry")

_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}
_MAX_RETRY_AFTER_SECONDS = 5.0


def _parse_retry_after(header_val: Optional[str]) -> Optional[float]:
    if not header_val:
        return None
    try:
        delay = float(header_val.strip())
        return max(0.0, min(delay, _MAX_RETRY_AFTER_SECONDS))
    except ValueError:
        return None


def request_with_retry(
    method: str,
    url: str,
    *,
    max_attempts: int = 2,
    base_delay_seconds: float = 0.5,
    sleep_fn: Callable[[float], None] = time.sleep,
    http_request_fn: Optional[Callable[..., httpx.Response]] = None,
    **kwargs: Any,
) -> httpx.Response:
    """Execute an HTTP request, retrying only temporary errors (429/5xx/timeouts)."""
    attempts = max(1, min(max_attempts, 3))
    caller = http_request_fn or httpx.request
    last_exc: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        try:
            resp = caller(method, url, **kwargs)
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < attempts:
                delay = _parse_retry_after(resp.headers.get("Retry-After"))
                if delay is None:
                    delay = base_delay_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "op=http_retry | status=%s | attempt=%d/%d | wait=%.2fs | url=%s",
                    resp.status_code,
                    attempt,
                    attempts,
                    delay,
                    url.split("?")[0],
                )
                sleep_fn(delay)
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < attempts:
                delay = base_delay_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "op=http_retry | error=%s | attempt=%d/%d | wait=%.2fs | url=%s",
                    type(exc).__name__,
                    attempt,
                    attempts,
                    delay,
                    url.split("?")[0],
                )
                sleep_fn(delay)
                continue
            raise

    assert last_exc is not None
    raise last_exc
