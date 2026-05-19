#!/bin/zsh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${NATIVE_DESKTOP_QA_PORT:-5485}"
PID_FILE="$ROOT_DIR/.native-desktop-qa.pid"
LOG_FILE="$ROOT_DIR/native-desktop-qa.log"

if [[ -f "$PID_FILE" ]]; then
  PID="$(cat "$PID_FILE")"
  if kill -0 "$PID" 2>/dev/null; then
    echo "Stopping Native Desktop QA Recorder on port $PORT..."
    kill "$PID" 2>/dev/null || true
    rm -f "$PID_FILE"
    exit 0
  fi
  rm -f "$PID_FILE"
fi

cd "$ROOT_DIR"
echo "Starting Native Desktop QA Recorder on http://127.0.0.1:$PORT ..."
PYTHONPATH=packages NATIVE_DESKTOP_QA_PORT="$PORT" nohup python3 packages/native_desktop_qa/server.py > "$LOG_FILE" 2>&1 &
echo "$!" > "$PID_FILE"
echo "Log: $LOG_FILE"
