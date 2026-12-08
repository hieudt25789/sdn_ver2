"""
Probe <-> PACT Load Balancer interface.

Person 2 implements ProbeProvider.
Person 1 consumes the returned metrics in PACT Selector.

Contract:
- get_metrics() returns metrics indexed by backend IP.
- ts uses time.monotonic() seconds.
- loss_pct is expressed as percentage: 0.0 to 100.0.
- state is one of: healthy, degraded, unhealthy.
- rtt_history contains RTT samples in milliseconds, oldest first.
"""

from typing import Dict, List, Literal, Protocol, TypedDict


ServerState = Literal["healthy", "degraded", "unhealthy"]


class ServerMetrics(TypedDict):
    rtt_ms: float
    rtt_ewma: float
    loss_pct: float
    state: ServerState
    ts: float
    rtt_history: List[float]
    probe_ok: bool


ProbeMetrics = Dict[str, ServerMetrics]


class ProbeProvider(Protocol):
    """Interface that Person 2's Probe implementation must provide."""

    def get_metrics(self) -> ProbeMetrics:
        """
        Return the latest metrics for all backend servers.

        Example:
        {
            "10.0.0.3": {
                "rtt_ms": 1.25,
                "rtt_ewma": 1.40,
                "loss_pct": 0.0,
                "state": "healthy",
                "ts": 12345.67,
                "rtt_history": [1.30, 1.20, 1.25],
                "probe_ok": True,
            }
        }
        """
        ...


def validate_metrics(metrics: ProbeMetrics) -> None:
    """Validate the data contract before passing metrics to PACT."""

    if not isinstance(metrics, dict):
        raise TypeError("get_metrics() must return a dictionary")

    required_fields = {
        "rtt_ms",
        "rtt_ewma",
        "loss_pct",
        "state",
        "ts",
        "rtt_history",
        "probe_ok",
    }

    valid_states = {"healthy", "degraded", "unhealthy"}

    for server_ip, data in metrics.items():
        if not isinstance(data, dict):
            raise TypeError(f"Metrics for {server_ip} must be a dictionary")

        missing = required_fields - data.keys()
        if missing:
            raise ValueError(
                f"Metrics for {server_ip} missing fields: {sorted(missing)}"
            )

        if data["state"] not in valid_states:
            raise ValueError(
                f"Invalid state for {server_ip}: {data['state']}"
            )

        if not 0.0 <= float(data["loss_pct"]) <= 100.0:
            raise ValueError(
                f"loss_pct for {server_ip} must be between 0 and 100"
            )

        if not isinstance(data["rtt_history"], list):
            raise TypeError(
                f"rtt_history for {server_ip} must be a list"
            )

        if not isinstance(data["probe_ok"], bool):
            raise TypeError(
                f"probe_ok for {server_ip} must be bool"
            )
