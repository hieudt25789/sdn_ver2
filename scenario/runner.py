import argparse
import csv
import time
import yaml

from pathlib import Path
from datetime import datetime, timezone


BASE_DIR = Path(__file__).resolve().parents[1]

TIMELINE_FILE = BASE_DIR / "scenario" / "timeline.yaml"
DEFAULT_EVENTS_FILE = BASE_DIR / "results" / "events.csv"

VALID_EVENTS = {
    "start_load",
    "stop_load",
    "flood_start",
    "flood_stop",
    "server_stop",
    "server_start"
}

EVENT_FIELDS = [
    "timestamp",
    "planned_time_s",
    "actual_time_s",
    "event_type",
    "target",
    "details",
    "status"
]


def load_timeline():
    with open(TIMELINE_FILE, "r", encoding="utf-8") as file:
        data = yaml.safe_load(file)

    if not isinstance(data, dict):
        raise ValueError("Timeline must be a YAML dictionary")

    scenario = data.get("scenario")
    events = data.get("events")

    if not isinstance(scenario, dict):
        raise ValueError("Missing scenario configuration")

    if not isinstance(events, list) or not events:
        raise ValueError("Timeline has no events")

    duration = scenario.get("duration_seconds")

    if not isinstance(duration, (int, float)) or duration <= 0:
        raise ValueError("Invalid scenario duration")

    previous_time = -1

    for index, event in enumerate(events):
        if not isinstance(event, dict):
            raise ValueError("Invalid event at index {}".format(index))

        event_type = event.get("type")
        event_time = event.get("time")
        target = event.get("target")

        if event_type not in VALID_EVENTS:
            raise ValueError("Unknown event: {}".format(event_type))

        if not isinstance(event_time, (int, float)):
            raise ValueError("Invalid event time at index {}".format(index))

        if event_time < 0 or event_time > duration:
            raise ValueError("Event time outside scenario")

        if event_time < previous_time:
            raise ValueError("Events must be time ordered")

        if not target:
            raise ValueError("Missing event target at index {}".format(index))

        previous_time = event_time

    return data


def write_event(writer, event, actual_time):
    writer.writerow({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "planned_time_s": event["time"],
        "actual_time_s": round(actual_time, 3),
        "event_type": event["type"],
        "target": event["target"],
        "details": event.get("details", ""),
        "status": "SIMULATED"
    })


def run_scenario(dry_run=True, events_file=DEFAULT_EVENTS_FILE):
    if not dry_run:
        raise RuntimeError(
            "LIVE execution is not implemented. Use --dry-run."
        )

    data = load_timeline()

    scenario = data["scenario"]
    events = data["events"]

    events_file = Path(events_file).expanduser().resolve()
    events_file.parent.mkdir(parents=True, exist_ok=True)

    with open(
        events_file,
        "w",
        newline="",
        encoding="utf-8"
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=EVENT_FIELDS
        )

        writer.writeheader()
        file.flush()

        start_time = time.monotonic()

        print("Scenario:", scenario.get("name", "unnamed"))
        print("Duration:", scenario["duration_seconds"])
        print("Mode: DRY-RUN")
        print("Events file:", events_file)

        for event in events:
            wait_time = (
                start_time + event["time"] - time.monotonic()
            )

            if wait_time > 0:
                time.sleep(wait_time)

            actual_time = time.monotonic() - start_time

            write_event(writer, event, actual_time)
            file.flush()

            deviation = actual_time - event["time"]

            print(
                "[SIMULATED] planned={}s actual={:.3f}s "
                "deviation={:+.3f}s | {} | {}".format(
                    event["time"],
                    actual_time,
                    deviation,
                    event["type"],
                    event["target"]
                )
            )

    print("Scenario completed.")
    print("Events saved to:", events_file)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate timeline without network actions"
    )

    parser.add_argument(
        "--events-output",
        default=str(DEFAULT_EVENTS_FILE),
        help="Path to the events CSV output"
    )

    args = parser.parse_args()

    if not args.dry_run:
        parser.error("Only --dry-run is supported in this version.")

    run_scenario(
        dry_run=True,
        events_file=args.events_output
    )
