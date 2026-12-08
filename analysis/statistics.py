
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


def calculate_jain_index(values):
    values = pd.Series(values).dropna().astype(float)

    if len(values) == 0:
        return None

    denominator = len(values) * (values ** 2).sum()

    if denominator == 0:
        return None

    return (values.sum() ** 2) / denominator


def print_section(title):
    print("\n--- {} ---".format(title))


def analyze(df, duration_seconds=None):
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

    # Throughput
    print_section("Throughput")

    if duration_seconds is not None and duration_seconds > 0:
        throughput = total / duration_seconds

        print("Experiment duration: {:.3f} seconds".format(
            duration_seconds
        ))

        print("Throughput: {:.3f} requests/second".format(
            throughput
        ))
    else:
        print("Not calculated: experiment duration is not provided.")
        print("Use --duration-seconds to provide the actual run duration.")
        print("CSV timestamps currently represent logging time,")
        print("not individual SMTP completion time.")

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

    # Session metrics
    print_section("Session metrics")

    print("Session duration average: unavailable")
    print("Session duration P95: unavailable")
    print("Session duration P99: unavailable")
    print("Reason: CSV does not contain session IDs or durations.")

    # Detection and recovery
    print_section("Detection and recovery metrics")

    print("Detection time: unavailable")
    print("Recovery time: unavailable")
    print("State changes: unavailable")
    print("Reason: actual backend state telemetry is not available.")

    # New sessions to flooded backend
    print_section("New sessions to flooded backend")

    print("Unavailable: session IDs and new-session information are missing.")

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
        help="Actual experiment duration in seconds"
    )

    args = parser.parse_args()

    if (
        args.duration_seconds is not None
        and args.duration_seconds <= 0
    ):
        parser.error("--duration-seconds must be greater than zero")

    df = load_results(args.input)

    analyze(
        df,
        duration_seconds=args.duration_seconds
    )


if __name__ == "__main__":
    main()
