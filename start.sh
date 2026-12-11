#!/usr/bin/env bash
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"
export PYTHONPATH="$PROJECT_DIR${PYTHONPATH:+:$PYTHONPATH}"

MODE="${1:-EQUAL}"
MODE="$(echo "$MODE" | tr '[:lower:]' '[:upper:]')"

ALGO="${2:-LC}"
ALGO="$(echo "$ALGO" | tr '[:lower:]' '[:upper:]')"

case "$MODE" in
    EQUAL|K1|K2) ;;
    *)
        echo "Usage: ./start.sh [EQUAL|K1|K2] [LC|RR|WRR|PACT]"
        exit 1
        ;;
esac

case "$ALGO" in
    LC)  CONTROLLER="controller/load_balancer.py" ;;
    RR)  CONTROLLER="controller/load_balancer_rr.py" ;;
    WRR)  CONTROLLER="controller/load_balancer_wrr.py" ;;
    PACT) CONTROLLER="controller/load_balancer_pact.py" ;;
    *)
        echo "ERROR: Algorithm không hợp lệ: $ALGO"
        echo "Chọn LC, RR, WRR hoặc PACT."
        exit 1
        ;;
esac

RYU_MANAGER="$HOME/ryu-env/bin/ryu-manager"

mkdir -p logs

if [ ! -x "$RYU_MANAGER" ]; then
    echo "ERROR: Không tìm thấy Ryu tại $RYU_MANAGER"
    exit 1
fi

if pgrep -f '[r]yu-manager.*controller/' >/dev/null; then
    echo "ERROR: Đã có Ryu controller đang chạy."
    exit 1
fi

if pgrep -f '[p]ython3 topology/topology.py' >/dev/null; then
    echo "ERROR: Mininet topology đang chạy."
    exit 1
fi

echo "Yêu cầu quyền root để Ryu truy cập Mininet namespace..."
sudo -v

echo "Starting Ryu controller..."
echo "Algorithm: $ALGO"
echo "Controller: $CONTROLLER"

sudo -n env MODE="$MODE" PYTHONPATH="$PYTHONPATH" nohup "$RYU_MANAGER" \
    --ofp-tcp-listen-port 6633 "$CONTROLLER" \
    > logs/controller.log 2>&1 &

sleep 3

CONTROLLER_PID="$(pgrep -f "[r]yu-manager.*${CONTROLLER}" | head -n 1 || true)"

if [ -z "$CONTROLLER_PID" ]; then
    echo "ERROR: Ryu không khởi động được."
    echo "Kiểm tra logs/controller.log"
    exit 1
fi

echo "$CONTROLLER_PID" > logs/controller.pid
echo "Ryu started. PID=$CONTROLLER_PID"

echo "Starting Mininet with MODE=$MODE, ALGO=$ALGO..."
echo "Nhấn Ctrl+C tại Mininet CLI để kết thúc topology."

sudo env MODE="$MODE" QUEUE_SIZE="${QUEUE_SIZE:-50}" /usr/bin/python3 topology/topology.py
