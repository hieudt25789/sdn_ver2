# SDN PACT Load Balancer - Interface Specification

## 1. Purpose

This document defines the interface between:

- Person 1: PACT Load Balancer and Ryu Controller.
- Person 2: Probe and Backend Monitoring.

The purpose is to standardize data exchange so that both components can be developed independently and integrated without modifying each other's internal implementation.

## 2. Responsibility

### Person 1 - PACT Load Balancer

- Implement PACT backend selection algorithm.
- Receive backend metrics from Probe.
- Calculate RTT, connection, trend and packet-loss scores.
- Apply server-state filtering and hysteresis.
- Select the backend and install OpenFlow rules.

### Person 2 - Probe

- Periodically probe backend servers.
- Measure RTT.
- Calculate RTT EWMA.
- Calculate packet loss over the latest 10 probes.
- Determine backend health state.
- Provide metrics through get_metrics().

## 3. Main Interface

Person 2 must provide the following method:

    get_metrics() -> dict

The method returns the latest monitoring metrics for all backend servers.

### 3.1 Data Format

The returned dictionary uses backend IP addresses as keys.

Example:

    {
        "10.0.0.3": {
            "rtt_ms": 1.25,
            "rtt_ewma": 1.40,
            "loss_pct": 0.0,
            "state": "healthy",
            "ts": 12345.67,
            "rtt_history": [1.30, 1.20, 1.25],
            "probe_ok": True
        },
        "10.0.0.4": {
            "rtt_ms": 2.10,
            "rtt_ewma": 2.00,
            "loss_pct": 10.0,
            "state": "healthy",
            "ts": 12345.67,
            "rtt_history": [1.90, 2.00, 2.10],
            "probe_ok": True
        }
    }

## 4. Field Specification

| Field | Data type | Description |
|---|---|---|
| rtt_ms | float | RTT of the latest successful probe, in milliseconds |
| rtt_ewma | float | Exponentially weighted moving average of RTT |
| loss_pct | float | Packet loss percentage, from 0 to 100 |
| state | string | Backend state: healthy, degraded or unhealthy |
| ts | float | Timestamp of the latest metrics update |
| rtt_history | list[float] | RTT history, ordered from oldest to newest |
| probe_ok | bool | Indicates whether the latest probe was successful |

## 5. Data Conventions

### 5.1 RTT

- Unit: milliseconds.
- rtt_ms represents the latest RTT measurement.
- rtt_ewma represents the smoothed RTT value.

### 5.2 Packet Loss

- Unit: percentage (%).
- Calculated over the latest 10 probes.
- Valid range: 0 to 100.

### 5.3 Backend State

The state must use one of the following values:

| State | Condition |
|---|---|
| healthy | Packet loss < 20% |
| degraded | 20% <= packet loss < 80% |
| unhealthy | 3 consecutive lost probes or packet loss >= 80% |

Recovery from unhealthy state requires 2 consecutive successful probes.

### 5.4 Timestamp

- ts must use time.monotonic().
- Person 1 and Person 2 must use the same monotonic clock reference.
- Metrics older than 3 seconds are considered stale by the PACT selector.

### 5.5 RTT History

- Samples must be ordered from oldest to newest.
- Values must be in milliseconds.
- The history must contain enough samples for the PACT Trend calculation.
- Person 1 uses the history to calculate RTT variation.

### 5.6 Probe Status

- True: latest probe succeeded.
- False: latest probe failed.

## 6. PACT Integration

Person 1 consumes the metrics returned by get_metrics().

The metrics are used as follows:

| Metric | PACT usage |
|---|---|
| rtt_ms / rtt_ewma | RTT score |
| loss_pct | Packet-loss score |
| state | Backend eligibility and degraded penalty |
| ts | Metrics freshness validation |
| rtt_history | RTT Trend calculation |
| probe_ok | Probe failure detection and fallback |

The connection count Ci and server weight Wi are maintained by the PACT Load Balancer and are not provided by Probe.

## 7. Integration Requirements

1. Person 2 must implement get_metrics() using the data format defined in this document.
2. Person 1 must consume the returned dictionary without depending on Probe's internal implementation.
3. Backend IP addresses must match the backend configuration in the Ryu Controller.
4. loss_pct must use percentage values, not decimal fractions.
5. ts must use time.monotonic(), not time.time().
6. Missing or stale metrics must be handled safely by the PACT selector.
7. Probe must not directly modify PACT selection decisions or OpenFlow rules.

## 8. Ownership

| Component | Owner |
|---|---|
| PACT algorithm | Person 1 |
| Ryu Controller integration | Person 1 |
| Probe implementation | Person 2 |
| RTT measurement | Person 2 |
| RTT EWMA | Person 2 |
| Packet loss measurement | Person 2 |
| Backend health monitoring | Person 2 |
| Interface specification | Person 1 and Person 2 |

## 9. Interface Status

- [x] Data structure defined
- [x] get_metrics() contract defined
- [x] Field types and units specified
- [x] Backend state conventions specified
- [x] Timestamp convention specified
- [ ] Person 2 implements Probe according to this contract
- [ ] Integration test between Probe and PACT
