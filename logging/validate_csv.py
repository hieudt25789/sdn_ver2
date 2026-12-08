import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path


EXPECTED_FIELDS = [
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

VALID_STATUSES = {
    "delivered",
    "rejected",
    "refused",
    "timeout"
}

VALID_PHASES = {
    "before",
    "during",
    "after"
}


def validate_csv(filepath):
    errors = []
    total_rows = 0
    status_counts = {status: 0 for status in VALID_STATUSES}
    phase_counts = {phase: 0 for phase in VALID_PHASES}

    path = Path(filepath)

    if not path.exists():
        print("FAIL: CSV file does not exist:", filepath)
        return False

    if path.stat().st_size == 0:
        print("FAIL: CSV file is empty")
        return False

    with open(path, "r", newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)

        if reader.fieldnames != EXPECTED_FIELDS:
            print("FAIL: CSV header does not match schema")
            print("Expected:", EXPECTED_FIELDS)
            print("Actual:  ", reader.fieldnames)
            return False

        for line_number, row in enumerate(reader, start=2):
            total_rows += 1

            for field in EXPECTED_FIELDS:
                if row.get(field) is None or not row[field].strip():
                    errors.append(
                        "Line {}: missing {}".format(
                            line_number, field
                        )
                    )

            try:
                datetime.fromisoformat(row["timestamp"])
            except (ValueError, TypeError):
                errors.append(
                    "Line {}: invalid timestamp".format(line_number)
                )

            if row["status"] not in VALID_STATUSES:
                errors.append(
                    "Line {}: invalid status {}".format(
                        line_number, row["status"]
                    )
                )
            else:
                status_counts[row["status"]] += 1

            if row["phase"] not in VALID_PHASES:
                errors.append(
                    "Line {}: invalid phase {}".format(
                        line_number, row["phase"]
                    )
                )
            else:
                phase_counts[row["phase"]] += 1

            try:
                rt_ms = float(row["rt_ms"])
                if rt_ms < 0:
                    raise ValueError()
            except (ValueError, TypeError):
                errors.append(
                    "Line {}: invalid rt_ms".format(line_number)
                )

            try:
                size = int(row["msg_size_bytes"])
                if size <= 0:
                    raise ValueError()
            except (ValueError, TypeError):
                errors.append(
                    "Line {}: invalid msg_size_bytes".format(
                        line_number
                    )
                )

            try:
                request_id = int(row["request_id"])
                if request_id <= 0:
                    raise ValueError()
            except (ValueError, TypeError):
                errors.append(
                    "Line {}: invalid request_id".format(line_number)
                )

    print("========== CSV VALIDATION ==========")
    print("File:", filepath)
    print("Total rows:", total_rows)

    print("\nStatus counts:")
    for status, count in sorted(status_counts.items()):
        print("{}: {}".format(status, count))

    print("\nPhase counts:")
    for phase, count in sorted(phase_counts.items()):
        print("{}: {}".format(phase, count))

    if total_rows == 0:
        errors.append("CSV contains no data rows")

    if errors:
        print("\nFAIL: {} error(s) found".format(len(errors)))
        for error in errors:
            print("-", error)
        return False

    print("\nPASS: CSV schema and data are valid")
    return True


def main():
    parser = argparse.ArgumentParser(
        description="Validate PACT-LB results CSV"
    )

    parser.add_argument(
        "file",
        nargs="?",
        default="results/results.csv",
        help="CSV file to validate"
    )

    args = parser.parse_args()

    success = validate_csv(args.file)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
