"""Lambda entry point. Checks each endpoint, stores the observations, and returns them.

Storage runs when ``TABLE_NAME`` is set. A failed write is logged with the
observations and re-raised: the log keeps the probe results, and the error
keeps a broken table from looking like a healthy run. The success path still
returns the observations.

A check that failed, that needed more than one attempt, or that was slow,
is logged. A fast first-attempt success is not. The line is written before
the table write, so a broken table does not drop it.
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict

from probe.checker import DEFAULT_LATENCY_THRESHOLD_MS, ProbeResult, check_url
from probe.writer import store_results

logger = logging.getLogger(__name__)


def parse_endpoints(raw: str) -> list[str]:
    """Split a comma-separated endpoint list, dropping blanks."""
    return [part.strip() for part in raw.split(",") if part.strip()]


def handler(event: dict, context: object) -> dict:
    """Probe every URL in the ENDPOINTS environment variable."""
    del event, context
    region = os.environ.get("AWS_REGION", "local")
    endpoints = parse_endpoints(os.environ.get("ENDPOINTS", ""))
    threshold_ms = _latency_threshold_ms()
    results = [check_url(url, latency_threshold_ms=threshold_ms) for url in endpoints]
    for result in results:
        _log_result(result)
    store_results(results, region=region)
    return {
        "region": region,
        "results": [asdict(result) for result in results],
    }


def _log_result(result: ProbeResult) -> None:
    """One line for a failure, a retry, or a slow check.

    A fast first-attempt success stays quiet.
    """
    if result.ok and result.attempts == 1 and not result.slow:
        return
    logger.info(
        "probe %s ok=%s slow=%s status=%s error=%s attempts=%d latency_ms=%s",
        result.url,
        result.ok,
        result.slow,
        result.status_code,
        result.error,
        result.attempts,
        result.latency_ms,
    )


def _latency_threshold_ms() -> float:
    """``LATENCY_THRESHOLD_MS`` when set, otherwise the checker default.

    A blank value uses the default. Anything else must be a positive number
    of milliseconds. A bad value fails the invocation before any request.
    """
    raw = os.environ.get("LATENCY_THRESHOLD_MS", "").strip()
    if not raw:
        return DEFAULT_LATENCY_THRESHOLD_MS
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(
            "LATENCY_THRESHOLD_MS must be a positive number of milliseconds"
        ) from exc
    if value <= 0:
        raise ValueError("LATENCY_THRESHOLD_MS must be a positive number of milliseconds")
    return value
