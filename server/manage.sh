#!/bin/bash
# Quan ly Mail Server tren cac host Mininet (h3, h4, h5).
#
# Cach dung (chay o terminal thuong, KHONG phai trong Mininet CLI,
# trong luc Mininet dang chay):
#   sudo ./server/manage.sh start|stop|restart|status
#
# Moi server chay trong network namespace cua host tuong ung qua mnexec,
# lang nghe 0.0.0.0:$PORT, nen IP 10.0.0.3/4/5 nhan duoc mail.

HOSTS=(h3 h4 h5)
PORT=25
MAX_SESSIONS=10

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_PY="$SCRIPT_DIR/mail_server.py"
RUN_DIR=/tmp/pact-lb          # pid, log va CSV cua tung server

if [ "$(id -u)" -ne 0 ]; then
  echo "Can chay bang sudo: sudo $0 $*"
  exit 1
fi

mkdir -p "$RUN_DIR"

# PID tien trinh bash cua host Mininet (vd: mininet:h3), rong neu khong co.
host_pid() {
  pgrep -f "^bash --norc --noediting -is mininet:$1\$" | head -n1
}

pid_file() {
  echo "$RUN_DIR/$1.pid"
}

is_running() {
  local f
  f="$(pid_file "$1")"
  [ -f "$f" ] && kill -0 "$(cat "$f")" 2>/dev/null
}

start() {
  for h in "${TARGETS[@]}"; do
    local hpid
    hpid="$(host_pid "$h")"

    if [ -z "$hpid" ]; then
      echo "$h: khong tim thay host Mininet (Mininet da chay chua?)"
      continue
    fi

    if is_running "$h"; then
      echo "$h: dang chay roi (pid $(cat "$(pid_file "$h")"))"
      continue
    fi

    echo "Starting mail server on $h (port $PORT)..."
    # mnexec -a: vao namespace cua host roi exec lenh, nen $! la PID cua
    # chinh tien trinh python mail_server.
    mnexec -a "$hpid" env \
      SERVER_ID="$h" \
      SMTP_PORT="$PORT" \
      SMTP_MAX_SESSIONS="$MAX_SESSIONS" \
      SMTP_LOG_FILE="$RUN_DIR/smtp-$h.csv" \
      python3 "$SERVER_PY" > "$RUN_DIR/$h.log" 2>&1 &
    echo $! > "$(pid_file "$h")"
  done

  sleep 1
  status
}

stop() {
  for h in "${TARGETS[@]}"; do
    local f pid
    f="$(pid_file "$h")"

    if ! is_running "$h"; then
      echo "$h: khong chay"
      rm -f "$f"
      continue
    fi

    pid="$(cat "$f")"
    kill -TERM "$pid"

    # Cho toi da 3 giay de server dung sach, sau do moi kill -9.
    for _ in 1 2 3 4 5 6; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    kill -0 "$pid" 2>/dev/null && kill -KILL "$pid"

    rm -f "$f"
    echo "$h: stopped"
  done
}

status() {
  for h in "${TARGETS[@]}"; do
    local hpid
    hpid="$(host_pid "$h")"

    if [ -z "$hpid" ]; then
      echo "$h: DOWN (khong co host Mininet)"
      continue
    fi

    # Thu mo ket noi TCP toi cong SMTP ngay ben trong namespace cua host.
    if mnexec -a "$hpid" timeout 2 bash -c "exec 3<>/dev/tcp/127.0.0.1/$PORT" 2>/dev/null; then
      echo "$h: UP   (port $PORT, log: $RUN_DIR/$h.log)"
    else
      echo "$h: DOWN (xem log: $RUN_DIR/$h.log)"
    fi
  done
}

# Host muc tieu: mac dinh tat ca; neu truyen $2 thi chi 1 host (vd: manage.sh stop h4).
if [ -n "$2" ]; then
  TARGETS=("$2")
else
  TARGETS=("${HOSTS[@]}")
fi

case "$1" in
  start)   start ;;
  stop)    stop ;;
  restart) stop; start ;;
  status)  status ;;
  *) echo "Usage: sudo $0 {start|stop|restart|status} [host]"; exit 1 ;;
esac
