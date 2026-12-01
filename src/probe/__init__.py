"""HTTP probes that record a status code and a latency.

A timeout or a connection failure is tried once more. They store each
observation, read a quorum, publish it, and notify when an endpoint moves
between up, degraded, and down.
"""

from probe.checker import ProbeResult, check_url

__all__ = ["ProbeResult", "check_url"]
