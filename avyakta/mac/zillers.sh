#!/bin/bash
# Avyakta on macOS: start, stop and look after the terminal.
#   zillers.sh daily | start | stop | restart | status | open | login | logs | lean | telegram
# Installed to ~/ZillersIndia/mac/zillers.sh by "Install Avyakta.command".
# Paper by default: real FYERS orders happen only when armed on the Live page.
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

notify() { osascript -e "display notification \"$1\" with title \"Avyakta\"" >/dev/null 2>&1 || true; }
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
  for name in margins telegram chartfeed server; do
    if running "$name"; then kill "$(cat "$PIDS/$name.pid")" 2>/dev/null && echo "  stopped $name"; fi
    rm -f "$PIDS/$name.pid"
  done
  # An older copy started by hand: only stop it if it is Avyakta.
  for pid in $(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null); do
    ps -o command= -p "$pid" | grep -q india_terminal && kill "$pid" 2>/dev/null && echo "  stopped an older terminal ($pid)"
  done
  sleep 1
}

start_all() {
  if [ ! -x "$PY" ]; then echo "Avyakta is not installed correctly: run the installer again."; exit 1; fi
  if lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1 && ! running server; then
    echo "Port $PORT is used by another program. Close it or run: $0 restart"; exit 1
  fi
  echo "Starting Avyakta on http://127.0.0.1:$PORT"
  # Zerodha leverage list: the stock universe shows only stocks above 3x while this is under 24h old.
  "$PY" scripts/refresh_sectors.py || echo "  Sector list missing: the paper risk check refuses trades until it downloads (rerun: $PY scripts/refresh_sectors.py)"
  "$PY" scripts/refresh_zerodha_margins.py || echo "  Zerodha margin list not refreshed: the stock list stays empty until it is (see work/logs/margins.log)"
  if ! running margins; then
    nohup "$PY" scripts/refresh_zerodha_margins.py --loop 3600 >>"$LOGS/margins.log" 2>&1 </dev/null &
    echo $! >"$PIDS/margins.pid"
  fi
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
    notify "FYERS login needed today: double-click 'FYERS Daily Login' (in ~/ZillersIndia/Shortcuts)."
    echo "  FYERS token missing or expired: double-click 'FYERS Daily Login' in ~/ZillersIndia/Shortcuts"
    echo "  (or the 'ZILLERS India' folder on your Desktop), or run: $APP/mac/zillers.sh login"
  fi
  echo "Avyakta is running: http://127.0.0.1:$PORT"
}

case "${1:-start}" in
  start)   start_all ;;
  stop)
    # The paper fleet and the data worker run as children of the web server and would outlive it: stop them through
    # the fleet's own STOP control first (open positions stay in the ledger), then every Avyakta process.
    echo "Stopping Avyakta"
    "$PY" -m india_terminal shutdown 2>/dev/null || true
    stop_all ;;
  restart) stop_all; start_all ;;
  open)    running server || start_all; open "http://127.0.0.1:$PORT/" ;;
  daily)
    # The one morning command: FYERS login (the only daily login: Angel One logs in by itself, the Upstox Analytics
    # Token lasts a year), read-only tests of the extra data providers, then the paper fleet (its checks run first).
    echo "1/4  FYERS daily login: a browser window opens; sign in to FYERS there."
    "$0" login || exit 1
    echo; echo "2/4  Extra data providers: read-only tests"
    for p in UPSTOX ANGEL; do
      if "$PY" -m india_terminal marketdata --smoke "$p" >/tmp/avyakta-smoke-$$.txt 2>&1; then echo "  $p: PASSED"
      else echo "  $p: $(grep -E '^(FAIL|WARN)' /tmp/avyakta-smoke-$$.txt | head -2 | tr '\n' ' ')"
        [ "$p" = UPSTOX ] && echo "  -> fix: new Analytics Token (account.upstox.com/developer/apps -> Analytics -> Generate Token), then: $PY -m india_terminal marketdata --keys UPSTOX"
      fi
    done
    rm -f /tmp/avyakta-smoke-$$.txt
    "$PY" -m india_terminal marketdata --status | sed 's/^/  /'
    echo; echo "3/4  Paper fleet"
    if "$PY" -m india_terminal status 2>/dev/null | grep -q "paper fleet: RUNNING"; then
      echo "  already running (to load new code: STOP FLEET on the System page, then run this again)"
    else
      nohup "$PY" -m india_terminal check --mode PAPER --launch >>"$LOGS/fleet.log" 2>&1 </dev/null &
      echo "  checks running, then the fleet starts (log: work/logs/fleet.log)"
      for _ in $(seq 1 90); do
        "$PY" -m india_terminal status 2>/dev/null | grep -q "paper fleet: RUNNING" && break
        sleep 2
      done
    fi
    echo; echo "4/4  Status"
    "$0" status
    "$PY" -c 'import json; from india_terminal import service; s=service.read("startup.json",{}); print("  checks:", s.get("verdict","?"))' 2>/dev/null || true
    open "http://127.0.0.1:$PORT/system" 2>/dev/null || true ;;
  status)
    for name in server chartfeed telegram margins; do
      if running "$name"; then echo "$name: running (pid $(cat "$PIDS/$name.pid"))"; else echo "$name: stopped"; fi
    done
    "$PY" -m india_terminal status 2>/dev/null || true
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
  lean)    bash "$APP/mac/install_lean.sh" ;;
  telegram)
    # One-time Telegram bot setup: token from @BotFather, then /setup inside your group links it.
    if ! has_env INDIA_TELEGRAM_BOT_TOKEN '.+'; then
      echo "Paste the bot token from @BotFather and press Enter (it is not shown on screen):"
      read -rs TOKEN; echo
      if ! [[ "$TOKEN" =~ ^[0-9]+:[A-Za-z0-9_-]{30,}$ ]]; then echo "That does not look like a bot token (like 123456789:AA...)."; exit 1; fi
      printf %s "$TOKEN" | "$PY" -c 'import sys; from india_terminal.telegram_bot import _write_env; _write_env({"INDIA_TELEGRAM_BOT_TOKEN": sys.stdin.read().strip()})'
      unset TOKEN; chmod 600 "$APP/.env"; echo "Token saved to .env."
    fi
    echo "Now, in Telegram: add the bot to your group, then send  /setup  in that group from your own account."
    echo "Waiting up to 5 minutes..."
    "$PY" -m india_terminal telegram --setup || exit 1
    "$PY" -m india_terminal telegram --test || exit 1
    if running telegram; then kill "$(cat "$PIDS/telegram.pid")" 2>/dev/null; rm -f "$PIDS/telegram.pid"; sleep 1; fi
    launch telegram telegram
    echo "Telegram bot running. It starts with Avyakta from now on." ;;
  *)       echo "usage: $0 daily|start|stop|restart|status|open|login|logs|lean|telegram"; exit 2 ;;
esac
