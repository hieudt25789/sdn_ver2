
import argparse
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates


REQUIRED_COLUMNS = [
    "timestamp",
    "server_id",
    "rt_ms",
    "phase"
]


def load_data(filepath):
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
            "Missing columns: {}".format(missing)
        )

    if df.empty:
        raise ValueError("CSV file is empty")

    return df


def load_events(filepath):
    if filepath is None:
        return None

    path = Path(filepath)

    if not path.exists():
        print("Warning: events file not found:", path)
        return None

    events = pd.read_csv(path)

    required = ["timestamp", "event_type"]

    if not all(col in events.columns for col in required):
        print("Warning: events CSV has an invalid schema.")
        return None

    events["timestamp"] = pd.to_datetime(
        events["timestamp"],
        errors="coerce",
        utc=True
    )

    return events.dropna(subset=["timestamp"])


def plot_backend_distribution(df, output_dir):
    backend = (
        df["server_id"]
        .fillna("unknown")
        .astype(str)
        .replace("", "unknown")
    )

    counts = backend.value_counts()

    plt.figure(figsize=(8, 5))
    counts.plot(kind="bar")

    plt.title("Request Distribution by Backend")
    plt.xlabel("Backend")
    plt.ylabel("Number of Requests")
    plt.xticks(rotation=0)
    plt.grid(axis="y", alpha=0.3)
    plt.tight_layout()

    output = output_dir / "backend_distribution.png"
    plt.savefig(output, dpi=150)
    plt.close()

    print("Created:", output)


def plot_backend_phase(df, output_dir):
    data = df.copy()

    data["server_id"] = (
        data["server_id"]
        .fillna("unknown")
        .astype(str)
        .replace("", "unknown")
    )

    data["phase"] = (
        data["phase"]
        .fillna("unknown")
        .astype(str)
    )

    distribution = pd.crosstab(
        data["server_id"],
        data["phase"]
    )

    ax = distribution.plot(
        kind="bar",
        figsize=(9, 5)
    )

    ax.set_title("Request Distribution by Backend and Phase")
    ax.set_xlabel("Backend")
    ax.set_ylabel("Number of Requests")
    ax.legend(title="Phase")
    ax.grid(axis="y", alpha=0.3)

    plt.xticks(rotation=0)
    plt.tight_layout()

    output = output_dir / "backend_phase_distribution.png"
    plt.savefig(output, dpi=150)
    plt.close()

    print("Created:", output)


def plot_phase_distribution(df, output_dir):
    phase = (
        df["phase"]
        .fillna("unknown")
        .astype(str)
    )

    counts = phase.value_counts()

    plt.figure(figsize=(8, 5))
    counts.plot(kind="bar")

    plt.title("Request Distribution by Phase")
    plt.xlabel("Phase")
    plt.ylabel("Number of Requests")
    plt.xticks(rotation=0)
    plt.grid(axis="y", alpha=0.3)
    plt.tight_layout()

    output = output_dir / "phase_distribution.png"
    plt.savefig(output, dpi=150)
    plt.close()

    print("Created:", output)


def plot_response_time(df, events, output_dir):
    data = df.copy()

    data["rt_ms"] = pd.to_numeric(
        data["rt_ms"],
        errors="coerce"
    )

    data["timestamp"] = pd.to_datetime(
        data["timestamp"],
        errors="coerce",
        utc=True
    )

    data = data.dropna(
        subset=["rt_ms"]
    ).reset_index(drop=True)

    data = data[data["rt_ms"] >= 0].copy()

    if data.empty:
        print("No valid response-time data.")
        return

    # Use real timestamps when available.
    use_timestamp = data["timestamp"].notna().all()

    fig, ax = plt.subplots(figsize=(11, 5))

    if use_timestamp:
        data = data.sort_values("timestamp")

        ax.plot(
            data["timestamp"],
            data["rt_ms"],
            marker="o",
            linestyle="-",
            label="Response time"
        )

        ax.set_xlabel("Timestamp")
        ax.xaxis.set_major_formatter(
            mdates.DateFormatter("%H:%M:%S")
        )

        # Mark flood start and stop using event timestamps.
        if events is not None:
            flood_events = events[
                events["event_type"].isin(
                    ["flood_start", "flood_stop"]
                )
            ]

            for _, event in flood_events.iterrows():
                event_time = event["timestamp"]

                if event["event_type"] == "flood_start":
                    ax.axvline(
                        event_time,
                        linestyle="--",
                        label="Flood start"
                    )

                elif event["event_type"] == "flood_stop":
                    ax.axvline(
                        event_time,
                        linestyle=":",
                        label="Flood stop"
                    )

            if not flood_events.empty:
                print(
                    "Flood event markers added from events CSV."
                )

    else:
        # Fallback when timestamps are invalid.
        ax.plot(
            range(1, len(data) + 1),
            data["rt_ms"],
            marker="o",
            label="Response time"
        )

        ax.set_xlabel("Request Number")
        print(
            "Warning: invalid timestamps; using request order."
        )

    ax.set_title("Response Time per Request")
    ax.set_ylabel("Response Time (ms)")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.autofmt_xdate()
    plt.tight_layout()

    output = output_dir / "response_time.png"
    plt.savefig(output, dpi=150)
    plt.close()

    print("Created:", output)

    if use_timestamp and events is not None:
        print(
            "Note: verify that request timestamps overlap "
            "the flood event timestamps."
        )


def main():
    parser = argparse.ArgumentParser(
        description="PACT-LB result visualization"
    )

    parser.add_argument(
        "--input",
        default="results/results.csv",
        help="Input request results CSV"
    )

    parser.add_argument(
        "--events",
        default="results/events.csv",
        help="Scenario events CSV"
    )

    parser.add_argument(
        "--output-dir",
        default="results/plots",
        help="Thu muc luu bieu do (moi lan chay nen co thu muc rieng)"
    )

    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    df = load_data(args.input)
    events = load_events(args.events)

    plot_backend_distribution(df, output_dir)
    plot_backend_phase(df, output_dir)
    plot_phase_distribution(df, output_dir)
    plot_response_time(df, events, output_dir)

    print("\nPlots generated successfully.")

    for path in sorted(output_dir.glob("*.png")):
        print(path)


if __name__ == "__main__":
    main()
