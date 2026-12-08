#!/bin/bash
# Cách dùng: ./manage.sh start|stop|status
HOSTS=(h3 h4 h5)
PORT=8025

start() {
  for h in "${HOSTS[@]}"; do
    echo "Starting mail server on $h..."
    # trong Mininet CLI: mX python3 server/mail_server.py &
  done
}

stop() {
  pkill -f mail_server.py
}

status() {
  for h in "${HOSTS[@]}"; do
    nc -zv $h $PORT 2>&1 | grep -q succeeded && echo "$h: UP" || echo "$h: DOWN"
  done
}

case "$1" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  *) echo "Usage: $0 {start|stop|status}" ;;
esac
