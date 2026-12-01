"""Decide up, degraded, down, or unknown from the three regional probes.

An endpoint is up, degraded, or down only when a majority of us-west-2,
us-east-1, and eu-west-1 have a fresh observation and agree. One region
cannot flip the status. A region with no observation inside the freshness
window does not vote, so stale or missing data stays unknown unless the
other two agree. A slow region answered, and it is not a failure.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

# The probe regions, in the order votes are reported. app.py deploys the
# same three. This module does not import the CDK app: synth runs app.py
# from the repo root, and the probe package lives under src/.
PROBE_REGIONS: tuple[str, ...] = ("us-west-2", "us-east-1", "eu-west-1")

# Probes run once a minute. Three minutes keeps a region that missed one
# or two runs, and drops a region that has been silent longer than that.
DEFAULT_FRESHNESS = timedelta(minutes=3)

Status = Literal["up", "degraded", "down", "unknown"]


@dataclass(frozen=True)
class Observation:
    """One region's sample.

    ``ok`` is false when the check failed. ``slow`` is an ok sample that
    took longer than the probe's threshold. A failure is not slow, and a
    missing flag is not slow.
    """

    region: str
    observed_at: datetime
    ok: bool
    slow: bool = False


@dataclass(frozen=True)
class QuorumResult:
    """The majority vote, and the regions on each side.

    ``up`` are fresh, ok, and not slow. ``degraded`` are fresh, ok, and
    slow. ``down`` are fresh failures. Lists follow ``PROBE_REGIONS``
    order. ``missing`` did not vote: no observation inside the freshness
    window. ``status`` is ``unknown`` unless down, or the ok regions, have
    a majority. It is ``degraded`` when the ok regions are a majority and
    the fast regions are not.
    """

    status: Status
    up: tuple[str, ...]
    down: tuple[str, ...]
    missing: tuple[str, ...]
    degraded: tuple[str, ...] = ()


def aggregate(
    observations: Sequence[Observation],
    *,
    now: datetime,
    freshness: timedelta = DEFAULT_FRESHNESS,
) -> QuorumResult:
    """Take each region's latest fresh observation and apply the majority.

    An observation is fresh when its time is inside ``[now - freshness, now]``.
    A later sample replaces an earlier one for the same region, including
    its ``slow`` flag. When two samples share a timestamp, the later one
    in ``observations`` wins. Regions outside ``PROBE_REGIONS`` are ignored.
    Naive datetimes are UTC. Down wins when two regions failed. Up wins
    when two regions are fresh, ok, and not slow. Otherwise two fresh ok
    regions, slow or not, are degraded.
    """
    if freshness <= timedelta(0):
        raise ValueError("freshness must be positive")

    now_utc = _as_utc(now)
    earliest = now_utc - freshness
    allowed = set(PROBE_REGIONS)
    latest: dict[str, Observation] = {}
    for observation in observations:
        if observation.region not in allowed:
            continue
        observed_at = _as_utc(observation.observed_at)
        if observed_at < earliest or observed_at > now_utc:
            continue
        current = latest.get(observation.region)
        if current is None or observed_at >= current.observed_at:
            latest[observation.region] = Observation(
                observation.region, observed_at, observation.ok, observation.slow
            )

    up = tuple(
        region
        for region in PROBE_REGIONS
        if region in latest and latest[region].ok and not latest[region].slow
    )
    degraded = tuple(
        region
        for region in PROBE_REGIONS
        if region in latest and latest[region].ok and latest[region].slow
    )
    down = tuple(region for region in PROBE_REGIONS if region in latest and not latest[region].ok)
    missing = tuple(region for region in PROBE_REGIONS if region not in latest)
    # More than half of the three regions: two must agree, and one cannot.
    needed = len(PROBE_REGIONS) // 2 + 1
    if len(down) >= needed:
        status: Status = "down"
    elif len(up) >= needed:
        status = "up"
    elif len(up) + len(degraded) >= needed:
        status = "degraded"
    else:
        status = "unknown"
    return QuorumResult(status=status, up=up, down=down, missing=missing, degraded=degraded)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
