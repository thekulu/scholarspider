"""Concurrency and Retry-After for public metadata requests."""

from __future__ import annotations

import math
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit


@dataclass
class _Provider:
    slots: threading.BoundedSemaphore
    lock: threading.Lock = field(default_factory=threading.Lock)
    retry_at: float = 0.0
    status: int = 429


_PROVIDERS = {
    host: _Provider(threading.BoundedSemaphore(limit))
    for host, limit in {
        "api.crossref.org": 1,
        "api.openalex.org": 2,
        "api2.openreview.net": 1,
        "www.ebi.ac.uk": 2,
        "api.openaire.eu": 2,
    }.items()
}


def retry_after(error: urllib.error.HTTPError) -> float | None:
    value = error.headers.get("Retry-After") if error.headers else None
    if value is None:
        return None
    try:
        delay = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
        delay = (when.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds()
    return max(0.0, delay) if math.isfinite(delay) else None


def _read_body(request: urllib.request.Request, timeout: float, check_cancelled) -> bytes:
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = bytearray()
        while True:
            check_cancelled()
            chunk = response.read1(65536)
            if not chunk:
                return bytes(data)
            data.extend(chunk)


def read_response(request: urllib.request.Request, timeout: float, check_cancelled=lambda: None) -> bytes:
    provider = _PROVIDERS.get(urlsplit(request.full_url).hostname)
    check_cancelled()
    if provider is None:
        return _read_body(request, timeout, check_cancelled)

    while not provider.slots.acquire(timeout=0.1):
        check_cancelled()
    try:
        while True:
            check_cancelled()
            with provider.lock:
                delay = provider.retry_at - time.monotonic()
                status = provider.status
            if delay <= 0:
                break
            if delay > timeout:
                raise urllib.error.HTTPError(
                    request.full_url, status, "Retry-After", {"Retry-After": str(math.ceil(delay))}, None,
                )
            time.sleep(min(0.1, delay))
        try:
            return _read_body(request, timeout, check_cancelled)
        except urllib.error.HTTPError as error:
            after = retry_after(error)
            if error.code == 429 and after is None:
                after = 1.0
            if error.code in (429, 503) and after is not None:
                with provider.lock:
                    if (until := time.monotonic() + after) > provider.retry_at:
                        provider.retry_at = until
                        provider.status = error.code
            raise
    finally:
        provider.slots.release()
