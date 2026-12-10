#!/bin/bash
# ==========================================================================
# PACT-LB - chay nhieu luot cho MOT thuat toan (12-13/12)
#
#   sudo ./scripts/run_batch.sh --algo PACT --repeat 3 --scenarios "M2 M4 M5 M6 M7"
#
# Controller + Mininet phai dang chay dung thuat toan (terminal 1:
#   ./start.sh K2 PACT). Doi thuat toan -> thoat Mininet, chay lai start.sh.
# Moi luot do run_experiment.sh ghi PASS/FAIL vao results/runs_index.csv.
# ==========================================================================

ALGO=""
REPEAT=3
SCENARIOS="M2 M4 M5 M6 M7 M3 M8"
PAUSE=10

while [ $# -gt 0 ]; do
    case "$1" in
        --algo) ALGO="$(echo "$2" | tr '[:lower:]' '[:upper:]')"; shift ;;
        --repeat) REPEAT="$2"; shift ;;
        --scenarios) SCENARIOS="$2"; shift ;;
        --pause) PAUSE="$2"; shift ;;
        -h|--help) sed -n 2,10p "$0"; exit 0 ;;
        *) echo "Tham so khong hop le: $1"; exit 1 ;;
    esac
    shift
done

[ -n "$ALGO" ] || { echo "Can --algo RR|WRR|LC|PACT"; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "Chay bang sudo"; exit 1; }

cd "$(dirname "$0")/.." || exit 1
BATCH_LOG="results/batch_$(date +%Y%m%d_%H%M%S)_${ALGO}.log"
mkdir -p results

total=0; pass=0
for s in $SCENARIOS; do
    for i in $(seq 1 "$REPEAT"); do
        total=$((total + 1))
        echo "=== [$total] $ALGO $s lan $i/$REPEAT ($(date +%T)) ===" | tee -a "$BATCH_LOG"
        ./scripts/run_experiment.sh --live --algo "$ALGO" --scenario "$s" 2>&1 \
            | tee -a "$BATCH_LOG" | grep -E "Run ID|Status|Reason"
        last="$(tail -n1 results/runs_index.csv)"
        case "$last" in *",PASS,"*) pass=$((pass + 1)) ;; esac
        # nghi giua 2 luot: flow cu het han, hang doi xa het
        sleep "$PAUSE"
    done
done

echo "======================================" | tee -a "$BATCH_LOG"
echo "Xong $ALGO: $pass/$total luot PASS. Log: $BATCH_LOG" | tee -a "$BATCH_LOG"
echo "Luot FAIL (can chay bu):" | tee -a "$BATCH_LOG"
grep ",live,$ALGO," results/runs_index.csv | grep -v ",PASS," | tee -a "$BATCH_LOG"
