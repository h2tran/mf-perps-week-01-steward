#!/bin/sh
# Restart-on-failure supervisor for the Meridian Perp Steward bot.
# Launched detached (setsid/nohup) so it does not depend on the session
# that started it; a cron watchdog also checks its pidfile and log.
set -u
cd "$(dirname "$0")" || exit 1
STATE_DIR="${STEWARD_HOME:-$HOME/.predicted-perps-week-01}"
mkdir -p "$STATE_DIR"
echo $$ > "$STATE_DIR/supervisor.pid"
while true; do
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] supervisor starting bot" >> "$STATE_DIR/bot.log"
  python3 bot.py >> "$STATE_DIR/bot.log" 2>&1 &
  BOT_PID=$!
  echo "$BOT_PID" > "$STATE_DIR/bot.pid"
  wait "$BOT_PID"
  CODE=$?
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] bot exited code=$CODE; restarting in 20s" >> "$STATE_DIR/bot.log"
  # A clean exit means the pre-close flatten finished; do not resurrect it.
  if [ "$CODE" -eq 0 ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] clean exit; supervisor stopping" >> "$STATE_DIR/bot.log"
    exit 0
  fi
  sleep 20
done
