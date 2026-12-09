
import argparse
from pathlib import Path

import pandas as pd


REQUIRED_COLUMNS = [
    "timestamp",
    "algo",
    "scenario",
    "run_id",
    "request_id",
    "server_id",
    "status",
    "rt_ms",
    "smtp_stage",
    "msg_size_bytes",
    "phase"
]

VALID_STATUSES = [
    "delivered",
    "rejected",
    "refused",
    "timeout"
]

VALID_PHASES = [
    "before",
    "during",
    "after"
]

# Trang thai duoc coi la "backend dang hong" khi tinh thoi gian phat hien.
DOWN_STATES = {"unhealthy", "degraded"}

# Schema file telemetry do Controller (Nguoi 1) ghi:
#   ts,backend,state
#   1700000000.123,10.0.0.3,unhealthy
#   1700000006.456,10.0.0.3,healthy
# ts: epoch giay (time.time()), CUNG dong ho voi flood.py de so sanh duoc.
# backend: IP backend (trung voi cot target cua flood events).
# state: healthy | degraded | unhealthy.
TELEMETRY_COLUMNS = ["ts", "backend", "state"]

# Schema file flood events do flood.py ghi:
#   ts,event_type,target,level
FLOOD_COLUMNS = ["ts", "event_type", "target", "level"]


def load_results(filepath):
    path = Path(filepath)

    if not path.exists():
        raise FileNotFoundError(
            "Results file not found: {}".format(path)
        )

    df = pd.read_csv(path)

    missing = [
        col for col in REQUIRED_COLUMNS
        if col not in df.columns
    ]

    if missing:
        raise ValueError(
            "Missing CSV columns: {}".format(missing)
        )

    if df.empty:
        raise ValueError("Results CSV is empty")

    return df


def load_telemetry(filepath):
    """Doc telemetry trang thai backend tu Controller. Tra ve None neu khong co."""
    if filepath is None:
        return None

    path = Path(filepath)
    if not path.exists():
        print("Telemetry file not found, bo qua: {}".format(path))
        return None

    df = pd.read_csv(path)

    missing = [c for c in TELEMETRY_COLUMNS if c not in df.columns]
    if missing:
        print("Telemetry thieu cot {}, bo qua.".format(missing))
        return None

    df["ts"] = pd.to_numeric(df["ts"], errors="coerce")
    df["backend"] = df["backend"].astype(str)
    df["state"] = df["state"].astype(str).str.lower()

    df = df.dropna(subset=["ts"]).sort_values("ts").reset_index(drop=True)

    if df.empty:
        return None

    return df


def load_flood_events(filepath):
    """Doc moc flood_start/flood_end tu flood.py. Tra ve None neu khong co."""
    if filepath is None:
        return None

    path = Path(filepath)
    if not path.exists():
        print("Flood events file not found, bo qua: {}".format(path))
        return None

    df = pd.read_csv(path)

    missing = [c for c in FLOOD_COLUMNS if c not in df.columns]
    if missing:
        print("Flood events thieu cot {}, bo qua.".format(missing))
        return None

    df["ts"] = pd.to_numeric(df["ts"], errors="coerce")
    df["event_type"] = df["event_type"].astype(str)
    df["target"] = df["target"].astype(str)

    df = df.dropna(subset=["ts"]).sort_values("ts").reset_index(drop=True)

    if df.empty:
        return None

    return df


def calculate_jain_index(values):
    values = pd.Series(values).dropna().astype(float)

    if len(values) == 0:
        return None

    denominator = len(values) * (values ** 2).sum()

    if denominator == 0:
        return None

    return (values.sum() ** 2) / denominator


def experiment_duration(df):
    """Thoi gian session cua ca run = tu request dau den request cuoi."""
    ts = pd.to_datetime(df["timestamp"], errors="coerce", utc=True).dropna()

    if len(ts) < 2:
        return None

    return (ts.max() - ts.min()).total_seconds()


def count_state_changes(telemetry):
    """Dem so lan backend doi trang thai, theo tung backend."""
    changes = {}

    for backend, group in telemetry.groupby("backend"):
        states = group.sort_values("ts")["state"].tolist()

        n = 0
        for prev, cur in zip(states, states[1:]):
            if cur != prev:
                n += 1

        changes[backend] = n

    return changes


def detection_recovery(telemetry, floods):
    """
    Ghep flood events voi telemetry de tinh thoi gian phat hien / phuc hoi.

    Voi moi flood_start cua mot backend:
      detection = lan dau backend -> DOWN_STATES sau flood_start, tru di flood_start.
    Voi flood_end tuong ung:
      recovery  = lan dau backend -> healthy sau flood_end, tru di flood_end.
    """
    rows = []

    for target in sorted(floods["target"].unique()):
        f = floods[floods["target"] == target].sort_values("ts")

        starts = f[f["event_type"] == "flood_start"]["ts"].tolist()
        ends = f[f["event_type"] == "flood_end"]["ts"].tolist()

        tel = telemetry[telemetry["backend"] == target].sort_values("ts")

        for i, start in enumerate(starts):
            down = tel[(tel["ts"] >= start) & (tel["state"].isin(DOWN_STATES))]
            detection = (down["ts"].iloc[0] - start) if len(down) else None

            recovery = None
            if i < len(ends):
                end = ends[i]
                up = tel[(tel["ts"] >= end) & (tel["state"] == "healthy")]
                recovery = (up["ts"].iloc[0] - end) if len(up) else None

            rows.append({
                "backend": target,
                "detection_s": detection,
                "recovery_s": recovery
            })

    return rows


def print_section(title):
    print("\n--- {} ---".format(title))


def analyze(df, duration_seconds=None, telemetry=None, floods=None):
    total = len(df)

    # Normalize status values
    df = df.copy()
    df["status"] = df["status"].fillna("unknown").astype(str).str.lower()

    delivered = (df["status"] == "delivered").sum()
    failed = total - delivered

    success_rate = delivered / total * 100
    failure_rate = failed / total * 100

    print("\n========== PACT-LB STATISTICS ==========")

    print("Total requests:", total)
    print("Delivered:", delivered)
    print("Failed:", failed)
    print("Success rate: {:.2f}%".format(success_rate))
    print("Failure rate: {:.2f}%".format(failure_rate))

    # Status statistics
    print_section("Failure rate by type")

    for status in VALID_STATUSES:
        count = (df["status"] == status).sum()
        rate = count / total * 100

        print("{}: {} ({:.2f}%)".format(
            status, count, rate
        ))

    unknown_status = (~df["status"].isin(VALID_STATUSES)).sum()

    if unknown_status:
        print("Unknown status:", unknown_status)

    # Response time
    print_section("Response time")

    rt = pd.to_numeric(
        df["rt_ms"], errors="coerce"
    ).dropna()

    rt = rt[rt >= 0]

    if len(rt) > 0:
        print("Valid samples:", len(rt))
        print("Average: {:.3f} ms".format(rt.mean()))
        print("P95: {:.3f} ms".format(rt.quantile(0.95)))
        print("P99: {:.3f} ms".format(rt.quantile(0.99)))
    else:
        print("No valid response-time data")

    # Session / experiment duration
    print_section("Session metrics")

    measured_duration = experiment_duration(df)

    if measured_duration is not None:
        print("Experiment session duration: {:.3f} seconds".format(
            measured_duration
        ))
        print("(tu request dau den request cuoi, cot timestamp cua results.csv)")
    else:
        print("Session duration: unavailable (thieu timestamp hop le)")

    # Throughput
    print_section("Throughput")

    # Uu tien duration nguoi dung cung cap; neu khong, dung duration do duoc.
    effective_duration = duration_seconds
    if effective_duration is None:
        effective_duration = measured_duration

    if effective_duration is not None and effective_duration > 0:
        throughput = total / effective_duration

        source = "tham so --duration-seconds" if duration_seconds else "timestamp CSV"
        print("Duration ({}): {:.3f} seconds".format(source, effective_duration))
        print("Throughput: {:.3f} requests/second".format(throughput))
    else:
        print("Not calculated: khong xac dinh duoc thoi gian run.")

    # Backend distribution
    print_section("Requests by backend")

    backend = df["server_id"].fillna("unknown").astype(str)
    backend = backend.replace("", "unknown")

    print(backend.value_counts().to_string())

    known_backend = backend[
        ~backend.isin(["unknown", "nan", "None"])
    ]

    if len(known_backend) == 0:
        print("No known backend information.")
    else:
        print("Known backend requests:", len(known_backend))

    # Phase distribution
    print_section("Requests by phase")

    phase = df["phase"].fillna("unknown").astype(str)
    print(phase.value_counts().to_string())

    # Backend x phase distribution
    print_section("Backend x phase distribution")

    distribution = pd.crosstab(
        backend,
        phase
    )

    print(distribution.to_string())

    # Jain fairness index
    print_section("Jain fairness index")

    known_backend_counts = known_backend.value_counts()

    if len(known_backend_counts) >= 2:
        fairness = calculate_jain_index(
            known_backend_counts
        )

        print("Jain index: {:.4f}".format(fairness))
        print("Range: 0 to 1; closer to 1 means more balanced.")
    else:
        print(
            "Not calculated: need at least two known backends."
        )

    # Detection and recovery (tu telemetry Controller + flood events)
    print_section("Detection and recovery metrics")

    if telemetry is None:
        print("Detection/recovery: unavailable (thieu telemetry Controller).")
        print("Cung cap bang: --telemetry <file ts,backend,state>")
    else:
        changes = count_state_changes(telemetry)
        print("State changes per backend:")
        for backend_id in sorted(changes):
            print("  {}: {} lan doi trang thai".format(backend_id, changes[backend_id]))

        if floods is None:
            print("Detection/recovery time: can them --events (flood_start/flood_end).")
        else:
            rows = detection_recovery(telemetry, floods)

            if not rows:
                print("Khong ghep duoc flood event voi telemetry.")
            else:
                for r in rows:
                    det = ("{:.3f} s".format(r["detection_s"])
                           if r["detection_s"] is not None else "khong phat hien")
                    rec = ("{:.3f} s".format(r["recovery_s"])
                           if r["recovery_s"] is not None else "chua phuc hoi")
                    print("  backend {}: detection={}, recovery={}".format(
                        r["backend"], det, rec
                    ))

                dets = [r["detection_s"] for r in rows if r["detection_s"] is not None]
                recs = [r["recovery_s"] for r in rows if r["recovery_s"] is not None]

                if dets:
                    print("Detection time trung binh: {:.3f} s".format(sum(dets) / len(dets)))
                if recs:
                    print("Recovery time trung binh: {:.3f} s".format(sum(recs) / len(recs)))

    print("\n========== END OF STATISTICS ==========")


def main():
    parser = argparse.ArgumentParser(
        description="PACT-LB result statistics"
    )

    parser.add_argument(
        "--input",
        default="results/results.csv",
        help="Input results CSV"
    )

    parser.add_argument(
        "--duration-seconds",
        type=float,
        default=None,
        help="Actual experiment duration in seconds (ghi de duration do tu timestamp)"
    )

    parser.add_argument(
        "--telemetry",
        default=None,
        help="Controller telemetry CSV (cot: ts,backend,state)"
    )

    parser.add_argument(
        "--events",
        default=None,
        help="Flood events CSV tu flood.py (cot: ts,event_type,target,level)"
    )

    args = parser.parse_args()

    if (
        args.duration_seconds is not None
        and args.duration_seconds <= 0
    ):
        parser.error("--duration-seconds must be greater than zero")

    df = load_results(args.input)
    telemetry = load_telemetry(args.telemetry)
    floods = load_flood_events(args.events)

    analyze(
        df,
        duration_seconds=args.duration_seconds,
        telemetry=telemetry,
        floods=floods
    )


if __name__ == "__main__":
    main()
