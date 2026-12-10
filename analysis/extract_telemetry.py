"""
Trich telemetry trang thai backend tu log cua Controller (Nguoi 1).

Dong log Controller ghi (controller/load_balancer_pact.py):
  [SERVER STATE] ts=1765371234.123456 server=10.0.0.3 healthy -> unhealthy reason=...

Ket qua: CSV  ts,backend,state   (dung schema analysis/statistics.py --telemetry)

Dung:
  python3 analysis/extract_telemetry.py logs/controller.log \
      --output results/runs/<run_id>/telemetry.csv --since <epoch> --until <epoch>
"""

import argparse
import csv
import re
import sys
from pathlib import Path


STATE_RE = re.compile(
    r"\[SERVER STATE\]\s+ts=(?P<ts>[0-9.]+)\s+server=(?P<ip>\S+)\s+"
    r"(?P<old>\w+)\s*->\s*(?P<new>\w+)"
)

VALID = {"healthy", "degraded", "unhealthy"}


def extract(log_path, since=None, until=None):
    rows = []
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            m = STATE_RE.search(line)
            if not m:
                continue
            ts = float(m.group("ts"))
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            new = m.group("new").lower()
            if new in ("true", "up"):
                new = "healthy"
            elif new in ("false", "down"):
                new = "unhealthy"
            if new not in VALID:
                continue
            rows.append({"ts": ts, "backend": m.group("ip"), "state": new})
    rows.sort(key=lambda r: r["ts"])
    return rows


def main():
    p = argparse.ArgumentParser(description="Controller log -> telemetry CSV")
    p.add_argument("log", help="logs/controller.log")
    p.add_argument("--output", required=True)
    p.add_argument("--since", type=float, default=None, help="epoch bat dau lan chay")
    p.add_argument("--until", type=float, default=None, help="epoch ket thuc lan chay")
    args = p.parse_args()

    if not Path(args.log).exists():
        print("Khong thay log controller:", args.log)
        sys.exit(1)

    rows = extract(args.log, args.since, args.until)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["ts", "backend", "state"])
        w.writeheader()
        w.writerows(rows)

    print("Telemetry: {} lan doi trang thai -> {}".format(len(rows), args.output))


if __name__ == "__main__":
    main()
