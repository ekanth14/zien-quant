#!/bin/bash
# ZILLERS India on macOS: start, stop and look after the terminal.
#   zillers.sh start | stop | restart | status | open | login | logs
# Installed to ~/ZillersIndia/mac/zillers.sh by "Install ZILLERS India.command".
# Paper trading only: nothing here places real orders.
set -u
APP="$(cd "$(dirname "$0")/.." && pwd)"
PY="$APP/venv/bin/python"
PORT="${ZILLERS_PORT:-8900}"
LOGS="$APP/work/logs"
PIDS="$APP/work/pids"
mkdir -p "$LOGS" "$PIDS"
cd "$APP" || exit 1
# python.org builds of Python ship without CA certificates; use certifi's bundle for HTTPS (NSE, FYERS, Telegram).
CERTS="$("$PY" -c 'import certifi; print(certifi.where())' 2>/dev/null)"
[ -n "$CERTS" ] && export SSL_CERT_FILE="$CERTS"
export PYTHONUNBUFFERED=1

notify() { osascript -e "display notification \"$1\" with title \"ZILLERS India\"" >/dev/null 2>&1 || true; }
has_env() { [ -f "$APP/.env" ] && grep -Eq "^$1=$2" "$APP/.env"; }
running() { [ -f "$PIDS/$1.pid" ] && kill -0 "$(cat "$PIDS/$1.pid")" 2>/dev/null; }

launch() {   # launch <name> <args...>: a background worker with its own log and pid file
  local name="$1"; shift
  if running "$name"; then echo "  $name already running"; return; fi
  nohup "$PY" -m india_terminal "$@" >>"$LOGS/$name.log" 2>&1 </dev/null &
  echo $! >"$PIDS/$name.pid"
  echo "  started $name (log: work/logs/$name.log)"
}

stop_all() {
  for name in telegram chartfeed server; do
    if running "$name"; then kill "$(cat "$PIDS/$name.pid")" 2>/dev/null && echo "  stopped $name"; fi
    rm -f "$PIDS/$name.pid"
  done
  # An older copy started by hand: only stop it if it is ZILLERS India.
  for pid in $(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null); do
    ps -o command= -p "$pid" | grep -q india_terminal && kill "$pid" 2>/dev/null && echo "  stopped an older terminal ($pid)"
  done
  sleep 1
}

start_all() {
  if [ ! -x "$PY" ]; then echo "ZILLERS India is not installed correctly: run the installer again."; exit 1; fi
  if lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1 && ! running server; then
    echo "Port $PORT is used by another program. Close it or run: $0 restart"; exit 1
  fi
  echo "Starting ZILLERS India on http://127.0.0.1:$PORT"
  launch server serve --port "$PORT"
  launch chartfeed chartfeed
  if has_env INDIA_TELEGRAM_BOT_TOKEN '.+' && has_env INDIA_TELEGRAM_GROUP_ID '-?[0-9]+'; then
    launch telegram telegram
  fi
  for _ in $(seq 1 30); do
    curl -s -o /dev/null "http://127.0.0.1:$PORT/" && break
    sleep 1
  done
  if ! curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then
    echo "The terminal did not start. Last lines of work/logs/server.log:"; tail -n 15 "$LOGS/server.log"; exit 1
  fi
  # FYERS tokens last one day: remind instead of failing quietly.
  if has_env FYERS_APP_ID '.+' && ! "$PY" -m india_terminal token >/dev/null 2>&1; then
    notify "FYERS login needed today: double-click 'FYERS Daily Login' on your Desktop."
    echo "  FYERS token missing or expired: double-click 'FYERS Daily Login' on your Desktop."
  fi
  echo "ZILLERS India is running: http://127.0.0.1:$PORT"
}

case "${1:-start}" in
  start)   start_all ;;
  stop)    echo "Stopping ZILLERS India"; stop_all ;;
  restart) stop_all; start_all ;;
  open)    running server || start_all; open "http://127.0.0.1:$PORT/" ;;
  status)
    for name in server chartfeed telegram; do
      if running "$name"; then echo "$name: running (pid $(cat "$PIDS/$name.pid"))"; else echo "$name: stopped"; fi
    done
    "$PY" -m india_terminal token 2>/dev/null || true ;;
  login)
    echo "FYERS daily login: a browser window opens; sign in to FYERS there."
    if "$PY" scripts/connect_fyers.py; then
      echo "Restarting the data workers with the new token"; stop_all; start_all
      notify "FYERS connected for today."
    else
      echo "The FYERS login did not finish. Run it again."; exit 1
    fi ;;
  logs)    tail -n 40 "$LOGS/server.log" ;;
  *)       echo "usage: $0 start|stop|restart|status|open|login|logs"; exit 2 ;;
esac
