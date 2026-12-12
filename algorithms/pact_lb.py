"""
PACT-LB selection core.

Pure selection logic: no Ryu dependency, no network calls, no global state.

Expected inputs:
    metrics = {
        "10.0.0.3": {
            "rtt_ms": 12.0,
            "rtt_ewma": 13.0,
            "loss_pct": 0.0,
            "state": "healthy",
            "ts": 12345.0,
            "rtt_history": [10.0, 11.0, 12.0, 12.5, 13.0, 12.0],
            "probe_ok": True,
        },
        ...
    }
    conn_count = {"10.0.0.3": 2, ...}
    weights = {"10.0.0.3": 3, ...}

rtt_history is ordered oldest -> newest and should contain at least
k+1 samples for the five-cycle trend calculation.
"""

from __future__ import annotations

import time
from typing import Dict, Mapping, Optional, Sequence, Tuple, Any


# Score component weights from PACT-LB specification.
W_RTT = 0.35
W_CONN = 0.35
W_TREND = 0.15
W_LOSS = 0.15

# Initial configurable penalty for degraded servers.
DEGRADED_PENALTY = 0.20

# Specification parameters.
STALE_AFTER_SECONDS = 3.0
HYSTERESIS_PERCENT = 0.05
TREND_K = 5

HEALTHY = "healthy"
DEGRADED = "degraded"
UNHEALTHY = "unhealthy"


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(float(value), high))


def _normalize(values: Mapping[str, float]) -> Dict[str, float]:
    """Min-max normalization; lower raw values are better."""
    if not values:
        return {}

    low = min(values.values())
    high = max(values.values())

    if high == low:
        return {key: 0.0 for key in values}

    return {
        key: (value - low) / (high - low)
        for key, value in values.items()
    }


def _trend_percent(server_metrics: Mapping[str, Any]) -> float:
    """
    Calculate RTT trend against the sample five probe cycles earlier.

    trend = max(0, RTT_now - RTT_k_ago) / RTT_k_ago

    If history is unavailable or the reference RTT is zero,
    trend is treated as zero until the metrics collector supplies samples.
    """
    history: Sequence[float] = server_metrics.get("rtt_history") or ()

    if len(history) < TREND_K + 1:
        return 0.0

    old_rtt = float(history[-(TREND_K + 1)])
    current_rtt = float(
        server_metrics.get("rtt_ewma", server_metrics.get("rtt_ms", history[-1]))
    )

    if old_rtt <= 0:
        return 0.0

    return max(0.0, current_rtt - old_rtt) / old_rtt


def _is_fresh(server_metrics: Mapping[str, Any], now: float) -> bool:
    ts = server_metrics.get("ts")

    if ts is None:
        return False

    try:
        age = now - float(ts)
    except (TypeError, ValueError):
        return False

    if age < 0 or age > STALE_AFTER_SECONDS:
        return False

    # Mot goi probe bi mat (probe_ok=False) KHONG phai "probe loi": do la
    # tin hieu Loss, da phan anh trong loss_pct/state. Neu coi la loi thi
    # server dang bi flood lam ca he thong roi ve Weighted LC, ma Weighted LC
    # bo qua RTT/Loss -> van dua phien vao server bi flood (do 12/12, M5).
    # Probe that su hong (thread chet, khong cap nhat) -> ts cu -> fallback o tren.
    return True



def _smtp_available(server_metrics: Mapping[str, Any]) -> bool:
    """Legacy metrics thiếu smtp_ok được xem là khả dụng."""
    smtp_ok = server_metrics.get("smtp_ok", True)
    return smtp_ok is not False and smtp_ok is not None


def _weighted_lc(
    candidates: Sequence[str],
    conn_count: Mapping[str, int],
    weights: Mapping[str, float],
    tie_cursor: int,
) -> Optional[str]:
    """Weighted least-connections fallback."""
    if not candidates:
        return None

    ratios = {}
    for ip in candidates:
        weight = max(float(weights.get(ip, 1.0)), 0.001)
        count = max(int(conn_count.get(ip, 0)), 0)
        ratios[ip] = count / weight

    best_value = min(ratios.values())
    tied = [
        ip for ip in candidates
        if abs(ratios[ip] - best_value) <= 1e-12
    ]

    return tied[tie_cursor % len(tied)]


def _calculate_scores(
    candidates: Sequence[str],
    metrics: Mapping[str, Mapping[str, Any]],
    conn_count: Mapping[str, int],
    weights: Mapping[str, float],
) -> Dict[str, float]:
    rtt_values = {}
    conn_values = {}
    trend_values = {}
    loss_values = {}

    for ip in candidates:
        item = metrics[ip]

        rtt_values[ip] = max(
            0.0,
            float(item.get("rtt_ewma", item.get("rtt_ms", 0.0)) or 0.0),
        )

        weight = max(float(weights.get(ip, 1.0)), 0.001)
        count = max(int(conn_count.get(ip, 0)), 0)
        conn_values[ip] = count / weight

        trend_values[ip] = _trend_percent(item)
        loss_values[ip] = _clamp(float(item.get("loss_pct", 0.0)), 0.0, 100.0)

    rtt_norm = _normalize(rtt_values)
    conn_norm = _normalize(conn_values)
    trend_norm = _normalize(trend_values)
    loss_norm = _normalize(loss_values)

    scores = {}

    for ip in candidates:
        score = (
            W_RTT * rtt_norm[ip]
            + W_CONN * conn_norm[ip]
            + W_TREND * trend_norm[ip]
            + W_LOSS * loss_norm[ip]
        )

        state = str(metrics[ip].get("state", HEALTHY)).lower()
        if state == DEGRADED:
            score += DEGRADED_PENALTY

        scores[ip] = score

    return scores


def select_backend(
    metrics: Mapping[str, Mapping[str, Any]],
    conn_count: Mapping[str, int],
    weights: Mapping[str, float],
    *,
    now: Optional[float] = None,
    tie_cursor: int = 0,
) -> Optional[str]:
    """
    Select a backend IP using PACT-LB.

    Returns:
        Selected backend IP, or None if no server is eligible.

    tie_cursor:
        Caller-managed counter used to rotate between near-equal candidates.
        Increment it in the caller after each selection to avoid global state.
    """
    if now is None:
        now = time.monotonic()

    if not metrics:
        return None

    # Only healthy and degraded servers may receive new connections.
    candidates = [
        ip for ip, item in metrics.items()
        if (
            str(item.get("state", UNHEALTHY)).lower()
            in (HEALTHY, DEGRADED)
            and _smtp_available(item)
        )
    ]

    if not candidates:
        return None

    # Any stale or failed probe triggers the specified Weighted LC fallback.
    if any(not _is_fresh(metrics[ip], now) for ip in candidates):
        return _weighted_lc(candidates, conn_count, weights, tie_cursor)

    scores = _calculate_scores(candidates, metrics, conn_count, weights)
    best_score = min(scores.values())

    # Hysteresis: rotate among servers whose scores are within 5% of best.
    tolerance = max(abs(best_score) * HYSTERESIS_PERCENT, 1e-12)
    tied = [
        ip for ip in candidates
        if scores[ip] - best_score <= tolerance
    ]

    tied.sort()
    return tied[tie_cursor % len(tied)]


__all__ = [
    "select_backend",
    "select_backend_with_details",
    "HEALTHY",
    "DEGRADED",
    "UNHEALTHY",
    "TREND_K",
    "DEGRADED_PENALTY",
]


def select_backend_with_details(
    metrics: Mapping[str, Mapping[str, Any]],
    conn_count: Mapping[str, int],
    weights: Mapping[str, float],
    *,
    now: Optional[float] = None,
    tie_cursor: int = 0,
) -> Dict[str, Any]:
    """
    Select a backend and return decision details for Controller logging.

    Returns:
        {
            "selected": backend_ip or None,
            "method": "PACT" | "Weighted LC" | "None",
            "scores": {ip: score},
            "states": {ip: state},
            "eligible": [ip, ...],
        }
    """
    if now is None:
        now = time.monotonic()

    states = {
        ip: str(item.get("state", UNHEALTHY)).lower()
        for ip, item in metrics.items()
    }

    candidates = [
        ip for ip, state in states.items()
        if (
            state in (HEALTHY, DEGRADED)
            and _smtp_available(metrics[ip])
        )
    ]

    result = {
        "selected": None,
        "method": "None",
        "scores": {},
        "states": states,
        "eligible": sorted(candidates),
    }

    if not candidates:
        return result

    # Stale or failed probe: use Weighted LC, do not report stale scores.
    if any(not _is_fresh(metrics[ip], now) for ip in candidates):
        result["selected"] = _weighted_lc(
            candidates, conn_count, weights, tie_cursor
        )
        result["method"] = "Weighted LC"
        return result

    scores = _calculate_scores(
        candidates, metrics, conn_count, weights
    )

    best_score = min(scores.values())
    tolerance = max(
        abs(best_score) * HYSTERESIS_PERCENT, 1e-12
    )

    tied = [
        ip for ip in candidates
        if scores[ip] - best_score <= tolerance
    ]

    tied.sort()

    result["selected"] = tied[tie_cursor % len(tied)]
    result["method"] = "PACT"
    result["scores"] = scores

    return result
