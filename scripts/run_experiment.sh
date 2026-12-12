#!/bin/bash
# ==========================================================================
# PACT-LB - chay tu dong MOT luot thuc nghiem (viec 3.6, Nguoi 3)
#
#   ./scripts/run_experiment.sh                         -> dry-run, timeline mac dinh
#   ./scripts/run_experiment.sh --scenario M4           -> dry-run M4
#   sudo ./scripts/run_experiment.sh --live --algo PACT --scenario M4
#
# Tham so:
#   --live                 chay that trong Mininet (can sudo, Mininet + Controller dang chay)
#   --algo  RR|WRR|LC|PACT ghi vao CSV/run_id (Controller phai chay dung thuat toan nay)
#   --scenario M1..M8      dung scenario/timelines/<M>.yaml; hoac duong dan file YAML
#   --controller-log FILE  log cua Ryu (mac dinh logs/controller.log)
#
# Moi luot: results/runs/<run_id>/ gom config.json, events.csv, results.csv,
# flood/events.csv, telemetry.csv, cpu.log, statistics.txt, plots/, status.txt
# ==========================================================================

MODE="dry"
ALGO="PACT"
SCENARIO=""
CONTROLLER_LOG=""

while [ $# -gt 0 ]; do
    case "$1" in
        --live) MODE="live" ;;
        --algo) ALGO="$(echo "$2" | tr '[:lower:]' '[:upper:]')"; shift ;;
        --scenario) SCENARIO="$2"; shift ;;
        --controller-log) CONTROLLER_LOG="$2"; shift ;;
        -h|--help) sed -n 2,18p "$0"; exit 0 ;;
        *) echo "Tham so khong hop le: $1"; exit 1 ;;
    esac
    shift
done

case "$ALGO" in RR|WRR|LC|PACT) ;; *) echo "ERROR: --algo phai la RR/WRR/LC/PACT"; exit 1 ;; esac

# ------------------------------------------
# 0. Thu muc du an, python, timeline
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

if [ -f "$PROJECT_DIR/venv/bin/python" ]; then
    PY="$PROJECT_DIR/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
else
    PY=python
fi

if [ -z "$SCENARIO" ]; then
    TIMELINE="$PROJECT_DIR/scenario/timeline.yaml"
elif [ -f "$SCENARIO" ]; then
    TIMELINE="$(cd "$(dirname "$SCENARIO")" && pwd)/$(basename "$SCENARIO")"
else
    TIMELINE="$PROJECT_DIR/scenario/timelines/$SCENARIO.yaml"
fi
if [ ! -f "$TIMELINE" ]; then
    echo "ERROR: khong tim thay timeline: $TIMELINE"
    exit 1
fi
SCEN_NAME="$($PY -c 'import sys,yaml;print(yaml.safe_load(open(sys.argv[1]))["scenario"].get("name","scenario"))' "$TIMELINE")"

CONTROLLER_LOG="${CONTROLLER_LOG:-$PROJECT_DIR/logs/controller.log}"

if [ "$MODE" = "live" ] && [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: che do --live can chay bang sudo."
    exit 1
fi

RUN_ID="run_$(date +%Y%m%d_%H%M%S)_${ALGO}_${SCEN_NAME}"
RUN_DIR="$PROJECT_DIR/results/runs/$RUN_ID"
BACKUP_DIR="$PROJECT_DIR/backup/$RUN_ID"
if [ -e "$RUN_DIR" ] || [ -e "$BACKUP_DIR" ]; then
    echo "ERROR: Run directory already exists."
    exit 1
fi
mkdir -p "$RUN_DIR" "$BACKUP_DIR" || exit 1

if [ "$MODE" = "live" ]; then
    STATUS="PASS"; REASON="Live experiment completed"
else
    STATUS="PASS_DRY_RUN"; REASON="Timeline simulation and validation completed"
fi

fail() {   # fail "<ly do>" : chi ghi ly do dau tien
    if [ "$STATUS" != "FAIL" ]; then
        STATUS="FAIL"; REASON="$1"
    fi
}

START_TIME=$(date +%s)
START_EPOCH=$(date +%s.%N)

echo "======================================"
echo "       PACT-LB EXPERIMENT"
echo "======================================"
echo "Run ID:   $RUN_ID"
echo "Mode:     $MODE | Algo: $ALGO | Scenario: $SCEN_NAME"
echo "Timeline: $TIMELINE"
echo "Start:    $(date)"

# ------------------------------------------
# 1. Kiem tra cau hinh + ghi config.json (truy vet run_id)
# ------------------------------------------
echo "[1/6] Checking configuration..."

if ! $PY - "$RUN_DIR" "$RUN_ID" "$MODE" "$ALGO" "$TIMELINE" "$START_EPOCH" \
        > "$RUN_DIR/config_check.log" 2>&1 <<'PYEOF'
import json, subprocess, sys, yaml
run_dir, run_id, mode, algo, timeline, start = sys.argv[1:7]

cfg = yaml.safe_load(open("config/config.yaml", encoding="utf-8"))
assert isinstance(cfg, dict), "Invalid YAML structure"
assert "network" in cfg and "experiment" in cfg, "Missing network/experiment section"
tl = yaml.safe_load(open(timeline, encoding="utf-8"))

def git(*a):
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""

def topology_env():
    """Doc MODE/QUEUE_SIZE tu tien trinh topology.py dang chay (can root)."""
    import os
    try:
        pids = subprocess.run(["pgrep", "-f", "topology/topology.py"],
                              capture_output=True, text=True).stdout.split()
        for pid in pids:
            raw = open("/proc/%s/environ" % pid, "rb").read().split(b"\0")
            env = dict(x.decode(errors="replace").split("=", 1) for x in raw if b"=" in x)
            if "MODE" in env:
                return {"MODE": env.get("MODE"), "QUEUE_SIZE": env.get("QUEUE_SIZE", "default")}
    except Exception:
        pass
    return {"MODE": "unknown", "QUEUE_SIZE": "unknown"}

def flood_levels():
    try:
        sys.path.insert(0, "server")
        from flood import load_levels
        return {k: "{}:{}".format(*v) for k, v in load_levels().items()}
    except Exception as exc:
        return {"error": str(exc)}

info = {
    "run_id": run_id, "mode": mode, "algo": algo,
    "topology": topology_env(),
    "flood_levels": flood_levels(),
    "scenario": tl["scenario"], "timeline_file": timeline,
    "events": tl["events"], "start_epoch": float(start),
    "load_generator": cfg.get("load_generator"),
    "scenario_exec": cfg.get("scenario_exec"),
    "git_branch": git("rev-parse", "--abbrev-ref", "HEAD"),
    "git_commit": git("rev-parse", "HEAD"),
    "git_dirty": bool(git("status", "--porcelain")),
}
json.dump(info, open(f"{run_dir}/config.json", "w"), indent=2, ensure_ascii=False)
print("Configuration is valid; commit", info["git_commit"][:8], "dirty" if info["git_dirty"] else "",
      "| topology", info["topology"])
PYEOF
then
    fail "Invalid configuration file"
fi
cp "$TIMELINE" "$RUN_DIR/timeline.yaml" 2>/dev/null

# ------------------------------------------
# 2. Theo doi CPU cua VM (muc 7: VM qua tai -> luot khong hop le)
# ------------------------------------------
CPU_PID=""
if command -v vmstat >/dev/null 2>&1; then
    vmstat -n 1 > "$RUN_DIR/cpu.log" 2>&1 &
    CPU_PID=$!
fi

# ------------------------------------------
# 3. Chay kich ban
# ------------------------------------------
if [ "$STATUS" != "FAIL" ]; then
    echo "[2/6] Running scenario ($MODE)..."

    if [ "$MODE" = "live" ]; then
        bash server/manage.sh start > "$RUN_DIR/servers_start.log" 2>&1

        # Cho Controller (health check 5 s, can 2 lan OK) nhan cac server
        # vua bat, giong nhau cho moi thuat toan.
        WARMUP="$($PY -c 'import yaml;print(yaml.safe_load(open("config/config.yaml")).get("scenario_exec",{}).get("warmup_seconds",12))')"
        echo "Warm-up ${WARMUP}s (cho Controller nhan server)..."
        sleep "$WARMUP"

        # Uu tien cao cho runner (chi bam gio): VM ban khong lam tre su kien.
        # Cac tien trinh con duoc runner dua ve muc uu tien 0.
        if nice -n -10 $PY scenario/runner.py --live \
                --timeline "$TIMELINE" \
                --run-dir "$RUN_DIR" \
                --run-id "$RUN_ID" \
                --algo "$ALGO" \
                > "$RUN_DIR/scenario.log" 2>&1; then
            echo "Scenario completed"
        else
            fail "Scenario execution failed (xem scenario.log)"
        fi

        bash server/manage.sh stop > "$RUN_DIR/servers_stop.log" 2>&1
    else
        if $PY scenario/runner.py --dry-run \
                --timeline "$TIMELINE" \
                --run-dir "$RUN_DIR" \
                > "$RUN_DIR/scenario.log" 2>&1; then
            echo "Scenario completed"
        else
            fail "Scenario execution failed (xem scenario.log)"
        fi
    fi
fi

END_EPOCH=$(date +%s.%N)
[ -n "$CPU_PID" ] && kill "$CPU_PID" 2>/dev/null

# Dry-run khong gui thu: tao results.csv chi co header.
if [ ! -f "$RUN_DIR/results.csv" ]; then
    printf '%s\n' \
    'timestamp,algo,scenario,run_id,request_id,server_id,status,rt_ms,smtp_stage,msg_size_bytes,phase' \
    > "$RUN_DIR/results.csv"
fi

# ------------------------------------------
# 4. Kiem tra hop le
# ------------------------------------------
echo "[3/6] Validating events/results..."

if [ "$STATUS" != "FAIL" ]; then
    if ! $PY - "$RUN_DIR" "$RUN_ID" "$MODE" "$TIMELINE" > "$RUN_DIR/validation.log" 2>&1 <<'PYEOF'
import csv, sys, yaml
from pathlib import Path

run_dir, run_id, mode, timeline = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]

EVENT_FIELDS = ["timestamp", "planned_time_s", "actual_time_s",
                "event_type", "target", "details", "status"]
RESULT_FIELDS = ["timestamp", "algo", "scenario", "run_id", "request_id", "server_id",
                 "status", "rt_ms", "smtp_stage", "msg_size_bytes", "phase"]

expected = yaml.safe_load(open(timeline, encoding="utf-8"))["events"]

with open(run_dir / "events.csv", newline="", encoding="utf-8") as f:
    r = csv.DictReader(f)
    if r.fieldnames != EVENT_FIELDS:
        raise SystemExit("Invalid events.csv schema")
    actual = list(r)

if len(actual) != len(expected):
    raise SystemExit("Event count mismatch: expected {}, got {}".format(len(expected), len(actual)))

for i, (row, plan) in enumerate(zip(actual, expected), start=1):
    if row["event_type"] != plan["type"] or row["target"] != str(plan["target"]):
        raise SystemExit("Event mismatch at row {}".format(i))
    dev = abs(float(row["actual_time_s"]) - float(row["planned_time_s"]))
    if dev > 1:
        raise SystemExit("Event {} ({}) lech {:.3f}s > 1s".format(i, row["event_type"], dev))
    if mode == "live":
        if row["status"] == "SIMULATED":
            raise SystemExit("Live run but event marked SIMULATED")
        if row["status"].startswith("FAILED"):
            raise SystemExit("Event {} {} -> {}".format(i, row["event_type"], row["status"]))
    elif row["status"] != "SIMULATED":
        raise SystemExit("Unexpected event status at row {}".format(i))

print("PASS: {} su kien dung thu tu, lech <= 1 s".format(len(actual)))

with open(run_dir / "results.csv", newline="", encoding="utf-8") as f:
    r = csv.DictReader(f)
    if r.fieldnames != RESULT_FIELDS:
        raise SystemExit("Invalid results.csv schema")
    rows = list(r)

if mode == "live":
    if not rows:
        raise SystemExit("results.csv khong co dong nao (load generator khong gui duoc thu)")
    other = [x for x in rows if x["run_id"] != run_id]
    if other:
        raise SystemExit("Co {} dong thuoc run_id khac".format(len(other)))
    unknown = sum(x["server_id"] == "unknown" for x in rows)
    delivered = sum(x["status"] == "delivered" for x in rows)
    print("Result rows:", len(rows), "| delivered:", delivered, "| server_id unknown:", unknown)
    if delivered == 0:
        raise SystemExit("Khong co thu nao delivered (mail server DOWN hoac Controller drop) - xem controller.log")
    if unknown == len(rows):
        raise SystemExit("Moi dong server_id=unknown -> kiem tra banner SMTP (ident PACT-LB <id>)")

    # Kich ban co flood: phai co flood_start va flood_end tu flood.py
    if any(e["type"] == "flood_start" for e in expected):
        fpath = run_dir / "flood" / "events.csv"
        if not fpath.exists():
            raise SystemExit("Thieu flood/events.csv (flood.py khong chay?)")
        fl = list(csv.DictReader(open(fpath, encoding="utf-8")))
        n_start = sum(x["event_type"] == "flood_start" for x in fl)
        n_end = sum(x["event_type"] == "flood_end" for x in fl)
        n_plan = sum(e["type"] == "flood_start" for e in expected)
        if n_start != n_plan or n_end != n_plan:
            raise SystemExit("flood/events.csv: start={} end={} (can {})".format(n_start, n_end, n_plan))
        print("PASS: flood/events.csv du {} cap start/end".format(n_plan))
else:
    print("Result rows:", len(rows))
PYEOF
    then
        fail "Validation: $(tail -n1 "$RUN_DIR/validation.log")"
    fi
fi

# ------------------------------------------
# 5. CPU cua VM: >= 5 giay lien tiep idle = 0 -> khong hop le
# ------------------------------------------
echo "[4/6] Checking VM CPU..."
if [ -s "$RUN_DIR/cpu.log" ]; then
    CPU_MSG="$($PY - "$RUN_DIR/cpu.log" <<'PYEOF'
import sys
lines = [l.split() for l in open(sys.argv[1]) if l.strip()]
hdr = next((l for l in lines if "id" in l and "us" in l), None)
if hdr is None:
    print("OK no-header"); sys.exit(0)
col = hdr.index("id")
idle = [int(l[col]) for l in lines if l[0].isdigit() and len(l) > col]
run = worst = 0
for v in idle:
    run = run + 1 if v <= 2 else 0
    worst = max(worst, run)
avg = 100 - sum(idle) / len(idle) if idle else 0
print(("SATURATED" if worst >= 5 else "OK") + " max_busy_streak={}s avg_cpu={:.1f}%".format(worst, avg))
PYEOF
)"
    echo "$CPU_MSG" > "$RUN_DIR/cpu_check.txt"
    echo "  $CPU_MSG"
    case "$CPU_MSG" in SATURATED*) fail "VM CPU qua tai ($CPU_MSG)" ;; esac
fi

# ------------------------------------------
# 6. Phan tich (chi live)
# ------------------------------------------
if [ "$MODE" = "live" ]; then
    echo "[5/6] Running analysis..."

    TEL_ARG=""
    if [ -f "$CONTROLLER_LOG" ]; then
        cp "$CONTROLLER_LOG" "$RUN_DIR/controller.log"
        if $PY analysis/extract_telemetry.py "$RUN_DIR/controller.log" \
                --output "$RUN_DIR/telemetry.csv" \
                --since "$START_EPOCH" --until "$END_EPOCH" > "$RUN_DIR/telemetry.log" 2>&1; then
            TEL_ARG="--telemetry $RUN_DIR/telemetry.csv"
        fi
    else
        echo "WARN: khong thay $CONTROLLER_LOG -> khong co detection/recovery"
    fi

    EV_ARG=""
    [ -f "$RUN_DIR/flood/events.csv" ] && EV_ARG="--events $RUN_DIR/flood/events.csv"

    $PY analysis/statistics.py --input "$RUN_DIR/results.csv" $EV_ARG $TEL_ARG \
        > "$RUN_DIR/statistics.txt" 2>&1 || echo "WARN: statistics failed"

    $PY analysis/plots.py --input "$RUN_DIR/results.csv" \
        --events "$RUN_DIR/events.csv" --output-dir "$RUN_DIR/plots" \
        > "$RUN_DIR/plots.log" 2>&1 || echo "WARN: plots failed"
fi

# ------------------------------------------
# 7. Tong ket + backup
# ------------------------------------------
echo "[6/6] Creating summary and backup..."
END_TIME=$(date +%s)
DURATION=$((END_TIME - START_TIME))

# Luot keo dai bat thuong (VM/may chu bi sleep, treo giua chung) -> khong hop le:
# moc thoi gian wall-clock bi nhay, detection/recovery sai.
if [ "$MODE" = "live" ]; then
    MAX_DURATION="$($PY -c 'import sys,yaml
tl = yaml.safe_load(open(sys.argv[1]))["scenario"]
cfg = yaml.safe_load(open("config/config.yaml")).get("scenario_exec", {})
print(int(float(tl.get("duration_seconds", 0)) + float(cfg.get("warmup_seconds", 12)) + 150))' "$TIMELINE" 2>/dev/null || echo 0)"
    if [ "$MAX_DURATION" -gt 0 ] && [ "$DURATION" -gt "$MAX_DURATION" ]; then
        fail "Luot keo dai ${DURATION}s > ${MAX_DURATION}s (VM bi sleep/treo?) - chay lai"
    fi
fi

write_status() {
cat > "$RUN_DIR/status.txt" <<EOF
RUN_ID=$RUN_ID
STATUS=$STATUS
REASON=$REASON
MODE=$MODE
ALGO=$ALGO
SCENARIO=$SCEN_NAME
START_TIME=$(date -d "@$START_TIME")
END_TIME=$(date -d "@$END_TIME")
DURATION_SECONDS=$DURATION
EOF
}
write_status

# Ghi 1 dong vao so tong hop moi luot (de 14/12 loc luot hop le)
INDEX="$PROJECT_DIR/results/runs_index.csv"
[ -f "$INDEX" ] || echo "run_id,mode,algo,scenario,status,reason,start,duration_s" > "$INDEX"
echo "$RUN_ID,$MODE,$ALGO,$SCEN_NAME,$STATUS,\"${REASON//\"/\'}\",$(date -d "@$START_TIME" +%FT%T),$DURATION" >> "$INDEX"

# File do sudo tao thuoc root -> tra quyen cho user de xem/xoa khong can sudo
if [ -n "$SUDO_USER" ]; then
    chown -R "$SUDO_USER": "$RUN_DIR" "$INDEX" 2>/dev/null
fi

if ! cp -r "$RUN_DIR/." "$BACKUP_DIR/" 2>/dev/null; then
    fail "Backup failed"
    write_status
    cp "$RUN_DIR/status.txt" "$BACKUP_DIR/" 2>/dev/null
fi
[ -n "$SUDO_USER" ] && chown -R "$SUDO_USER": "$BACKUP_DIR" 2>/dev/null

echo ""
echo "======================================"
echo "          EXPERIMENT RESULT"
echo "======================================"
echo "Run ID:   $RUN_ID"
echo "Status:   $STATUS"
echo "Reason:   $REASON"
echo "Duration: $DURATION seconds"
echo "Run dir:  $RUN_DIR"

[ "$STATUS" = "PASS" ] || [ "$STATUS" = "PASS_DRY_RUN" ]
