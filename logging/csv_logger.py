
import csv
from pathlib import Path
from datetime import datetime, timezone


CSV_FIELDS = [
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


class CSVLogger:

    def __init__(self, filepath="results/results.csv"):
        self.filepath = Path(filepath)
        self.filepath.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        self.file_exists = (
            self.filepath.exists()
            and self.filepath.stat().st_size > 0
        )

        self.file = open(
            self.filepath,
            "a",
            newline="",
            encoding="utf-8"
        )

        self.writer = csv.DictWriter(
            self.file,
            fieldnames=CSV_FIELDS
        )

        if not self.file_exists:
            self.writer.writeheader()

    def log(self, record):

        if record["status"] not in VALID_STATUSES:
            raise ValueError("Invalid status")

        if record["phase"] not in VALID_PHASES:
            raise ValueError("Invalid phase")

        row = {
            "timestamp": datetime.now(
                timezone.utc
            ).isoformat(),

            **record
        }

        self.writer.writerow(row)
        self.file.flush()

    def close(self):
        self.file.close()


if __name__ == "__main__":

    logger = CSVLogger()

    logger.log({
        "algo": "PACT",
        "scenario": "normal",
        "run_id": "test_001",
        "request_id": 1,
        "server_id": "h3",
        "status": "delivered",
        "rt_ms": 12.5,
        "smtp_stage": "DATA",
        "msg_size_bytes": 8961,
        "phase": "before"
    })

    logger.close()

    print("CSV logger test completed.")
