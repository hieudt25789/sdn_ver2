#!/bin/bash

# ==========================================
# PACT-LB ONE-CLICK EXPERIMENT
#   ./run_experiment.sh            -> DRY-RUN (mo phong, mac dinh)
#   sudo ./run_experiment.sh --live -> chay that trong Mininet
# ==========================================

MODE="dry"
if [ "$1" = "--live" ]; then
    MODE="live"
fi

# ------------------------------------------
# 0. XAC DINH THU MUC DU AN (khong hardcode $HOME/PACT-LB)
# ------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR"
while [ "$PROJECT_DIR" != "/" ] && [ ! -f "$PROJECT_DIR/config/config.yaml" ]; do
    PROJECT_DIR="$(dirname "$PROJECT_DIR")"
done

if [ ! -f "$PROJECT_DIR/config/config.yaml" ]; then
    echo "ERROR: khong tim thay config/config.yaml tu $SCRIPT_DIR"
    exit 1
fi

cd "$PROJECT_DIR" || exit 1

# Kich hoat venv neu co; khong co thi dung python he thong.
if [ -f "$PROJECT_DIR/venv/bin/activate" ]; then
    source "$PROJECT_DIR/venv/bin/activate"
fi

# Chon lenh python.
if command -v python >/dev/null 2>&1; then
    PY=python
else
    PY=python3
fi

# Che do live can root (mnexec).
if [ "$MODE" = "live" ] && [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: che do --live can chay bang sudo."
    exit 1
fi

RUN_ID="run_$(date +%Y%m%d_%H%M%S)"
RUN_DIR="$PROJECT_DIR/results/runs/$RUN_ID"
BACKUP_DIR="$PROJECT_DIR/backup/$RUN_ID"

if [ -e "$RUN_DIR" ] || [ -e "$BACKUP_DIR" ]; then
    echo "ERROR: Run directory already exists."
    exit 1
fi

mkdir -p "$RUN_DIR" "$BACKUP_DIR" || exit 1

if [ "$MODE" = "live" ]; then
    STATUS="PASS"
    REASON="Live experiment completed"
else
    STATUS="PASS_DRY_RUN"
    REASON="Timeline simulation and validation completed"
fi

START_TIME=$(date +%s)

echo "======================================"
echo "       PACT-LB EXPERIMENT"
echo "======================================"
echo "Run ID: $RUN_ID"
echo "Mode: $MODE"
echo "Start: $(date)"

# ------------------------------------------
# 1. CHECK CONFIGURATION
# ------------------------------------------

echo "[1/5] Checking configuration..."

if ! $PY -c '
import yaml

with open("config/config.yaml", encoding="utf-8") as f:
    config = yaml.safe_load(f)

assert isinstance(config, dict), "Invalid YAML structure"
assert "network" in config, "Missing network section"
assert "experiment" in config, "Missing experiment section"

print("Configuration is valid")
' > "$RUN_DIR/config_check.log" 2>&1; then
    STATUS="FAIL"
    REASON="Invalid configuration file"
fi

# ------------------------------------------
# 2. RUN SCENARIO
# ------------------------------------------

if [ "$STATUS" != "FAIL" ]; then
    echo "[2/5] Running scenario ($MODE)..."

    if [ "$MODE" = "live" ]; then
        # Khoi dong cac backend tren h3/h4/h5.
        bash server/manage.sh start > "$RUN_DIR/servers_start.log" 2>&1

        # Xoa results.csv cu de run nay chi chua du lieu cua chinh no.
        RESULTS_LIVE="$PROJECT_DIR/results/results.csv"
        rm -f "$RESULTS_LIVE"

        if $PY scenario/runner.py \
            --live \
            --events-output "$RUN_DIR/events.csv" \
            > "$RUN_DIR/scenario.log" 2>&1; then
            echo "Scenario completed"
        else
            STATUS="FAIL"
            REASON="Scenario execution failed"
        fi

        # Dung cac backend.
        bash server/manage.sh stop > "$RUN_DIR/servers_stop.log" 2>&1

        # Thu thap results.csv do load generator sinh ra vao RUN_DIR.
        if [ -f "$RESULTS_LIVE" ]; then
            cp "$RESULTS_LIVE" "$RUN_DIR/results.csv"
        fi
    else
        if $PY scenario/runner.py \
            --dry-run \
            --events-output "$RUN_DIR/events.csv" \
            > "$RUN_DIR/scenario.log" 2>&1; then
            echo "Scenario completed"
        else
            STATUS="FAIL"
            REASON="Scenario execution failed"
        fi
    fi
fi

# ------------------------------------------
# 3. CREATE ISOLATED RESULTS FILE
# ------------------------------------------

echo "[3/5] Preparing run-specific logs..."

if [ ! -f "$RUN_DIR/results.csv" ]; then
    printf '%s\n' \
    'timestamp,algo,scenario,run_id,request_id,server_id,status,rt_ms,smtp_stage,msg_size_bytes,phase' \
    > "$RUN_DIR/results.csv"
fi

# ------------------------------------------
# 4. VALIDATE RESULTS
# ------------------------------------------

echo "[4/5] Validating results..."

if [ "$STATUS" != "FAIL" ]; then
    if ! $PY - "$RUN_DIR" "$RUN_ID" "$MODE" <<'PYEOF'
import csv
import sys
import yaml
from pathlib import Path

run_dir = Path(sys.argv[1])
run_id = sys.argv[2]
mode = sys.argv[3]

events_file = run_dir / "events.csv"
results_file = run_dir / "results.csv"

event_fields = [
    "timestamp",
    "planned_time_s",
    "actual_time_s",
    "event_type",
    "target",
    "details",
    "status"
]

result_fields = [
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

if not events_file.exists() or events_file.stat().st_size == 0:
    raise SystemExit("Missing or empty events.csv")

if not results_file.exists() or results_file.stat().st_size == 0:
    raise SystemExit("Missing or empty results.csv")

with open("scenario/timeline.yaml", encoding="utf-8") as f:
    timeline = yaml.safe_load(f)

expected = timeline["events"]

with open(events_file, newline="", encoding="utf-8") as f:
    reader = csv.DictReader(f)

    if reader.fieldnames != event_fields:
        raise SystemExit("Invalid events.csv schema")

    actual = list(reader)

if len(actual) != len(expected):
    raise SystemExit(
        "Event count mismatch: expected {}, got {}".format(
            len(expected), len(actual)
        )
    )

failed_events = []

for index, (row, planned) in enumerate(zip(actual, expected)):
    if row["event_type"] != planned["type"]:
        raise SystemExit("Event type mismatch at row {}".format(index + 1))

    if row["target"] != str(planned["target"]):
        raise SystemExit("Event target mismatch at row {}".format(index + 1))

    if mode == "live":
        # Chay that: status khong duoc la SIMULATED. FAILED chi la canh bao.
        if row["status"] == "SIMULATED":
            raise SystemExit("Live run but event marked SIMULATED")
        if row["status"].startswith("FAILED"):
            failed_events.append((index + 1, row["event_type"], row["status"]))
    else:
        # Dry-run: moi su kien phai la SIMULATED, va sai lech thoi gian <= 1s.
        if row["status"] != "SIMULATED":
            raise SystemExit("Unexpected event status at row {}".format(index + 1))

        planned_time = float(row["planned_time_s"])
        actual_time = float(row["actual_time_s"])

        if abs(actual_time - planned_time) > 1:
            raise SystemExit("Event timing deviation exceeds 1 second")

with open(results_file, newline="", encoding="utf-8") as f:
    reader = csv.DictReader(f)

    if reader.fieldnames != result_fields:
        raise SystemExit("Invalid results.csv schema")

    result_rows = list(reader)

if mode != "live":
    for row in result_rows:
        if row["run_id"] != run_id:
            raise SystemExit("Found result belonging to another run")

print("PASS: events.csv schema valid")
print("PASS: all {} timeline events recorded".format(len(actual)))

if mode == "live":
    if failed_events:
        print("WARN: {} su kien FAILED:".format(len(failed_events)))
        for num, etype, st in failed_events:
            print("  row {} {} -> {}".format(num, etype, st))
    else:
        print("PASS: all events executed")
else:
    print("PASS: all timing deviations <= 1 second")

print("PASS: results.csv schema valid")
print("Result rows:", len(result_rows))
PYEOF
    then
        STATUS="FAIL"
        REASON="CSV validation failed"
    fi
fi

# ------------------------------------------
# 4b. ANALYSIS (chi che do live)
# ------------------------------------------

if [ "$MODE" = "live" ] && [ "$STATUS" != "FAIL" ]; then
    echo "[4b] Running analysis..."

    $PY analysis/statistics.py \
        --input "$RUN_DIR/results.csv" \
        --events "$RUN_DIR/events.csv" \
        > "$RUN_DIR/statistics.txt" 2>&1 || echo "WARN: statistics failed"

    $PY analysis/plots.py \
        --input "$RUN_DIR/results.csv" \
        --events "$RUN_DIR/events.csv" \
        > "$RUN_DIR/plots.log" 2>&1 || echo "WARN: plots failed"
fi

# ------------------------------------------
# 5. SUMMARY AND BACKUP
# ------------------------------------------

echo "[5/5] Creating summary and backup..."

if [ "$STATUS" = "PASS" ] || [ "$STATUS" = "PASS_DRY_RUN" ]; then
    cat > "$RUN_DIR/summary.txt" <<EOF
PACT-LB EXPERIMENT SUMMARY

Run ID: $RUN_ID
Mode: $MODE
Status: $STATUS
Events: checked against timeline.yaml
EOF
else
    echo "Run failed: $REASON" > "$RUN_DIR/summary.txt"
fi

END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

cat > "$RUN_DIR/status.txt" <<EOF
RUN_ID=$RUN_ID
STATUS=$STATUS
REASON=$REASON
MODE=$MODE
START_TIME=$(date -d "@$START_TIME")
END_TIME=$(date -d "@$END_TIME")
DURATION_SECONDS=$DURATION
EOF

# Backup the complete run, including status.
if cp -r "$RUN_DIR/." "$BACKUP_DIR/" 2>/dev/null; then
    echo "Backup completed"
else
    STATUS="FAIL"
    REASON="Backup failed"

    cat > "$RUN_DIR/status.txt" <<EOF
RUN_ID=$RUN_ID
STATUS=$STATUS
REASON=$REASON
MODE=$MODE
START_TIME=$(date -d "@$START_TIME")
END_TIME=$(date)
DURATION_SECONDS=$DURATION
EOF

    cp "$RUN_DIR/status.txt" "$BACKUP_DIR/" 2>/dev/null
fi

# ------------------------------------------
# FINAL STATUS
# ------------------------------------------

echo ""
echo "======================================"
echo "          EXPERIMENT RESULT"
echo "======================================"
echo "Run ID: $RUN_ID"
echo "Status: $STATUS"
echo "Reason: $REASON"
echo "Duration: $DURATION seconds"
echo "Run directory: $RUN_DIR"
echo "Backup directory: $BACKUP_DIR"

if [ "$STATUS" = "PASS" ] || [ "$STATUS" = "PASS_DRY_RUN" ]; then
    exit 0
else
    exit 1
fi
