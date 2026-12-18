#!/usr/bin/env bash
# Start the GI PLACE prototype at http://127.0.0.1:8001 . Stop with Ctrl+C.
# Any setting below can be overridden from the environment, e.g.
#   GI_PLACE_PORT=8002 ./start.sh
set -euo pipefail

cd "$(dirname "$0")"

# Python: GI_PLACE_PYTHON, else .venv in this folder, else the .venv of a GI_Dashboard folder beside it.
PYTHON="${GI_PLACE_PYTHON:-.venv/bin/python}"
if [[ -z "${GI_PLACE_PYTHON:-}" && ! -x "$PYTHON" && -x ../GI_Dashboard/.venv/bin/python ]]; then
  PYTHON=../GI_Dashboard/.venv/bin/python
fi
HOST="${GI_PLACE_HOST:-127.0.0.1}"
PORT="${GI_PLACE_PORT:-8001}"

if ! command -v "$PYTHON" >/dev/null; then
  echo "Python not found at $PYTHON. Create .venv (see README, Setup) or set GI_PLACE_PYTHON." >&2
  exit 1
fi
# The input folder's default is defined once, in backend/config.py.
GI_PLACE_INPUT_DIR="$("$PYTHON" -c 'from backend import config; print(config.INPUT_DIR)')"
export GI_PLACE_INPUT_DIR
if [[ ! -d "$GI_PLACE_INPUT_DIR" ]]; then
  echo "Input folder not found: $GI_PLACE_INPUT_DIR (set GI_PLACE_INPUT_DIR)." >&2
  exit 1
fi
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use. Stop the other process: lsof -nP -iTCP:$PORT -sTCP:LISTEN" >&2
  exit 1
fi

echo "GI PLACE prototype: http://$HOST:$PORT"
echo "Inputs (read-only): $GI_PLACE_INPUT_DIR"
# 'python -m uvicorn' avoids the venv's bin/uvicorn script, whose shebang still points at the pre-rename path.
exec "$PYTHON" -m uvicorn backend.app:app --host "$HOST" --port "$PORT"
