#!/usr/bin/env bash
# Run backend validation tests with the project's Python environment.
set -euo pipefail
cd "$(dirname "$0")"
# Python: GI_PLACE_PYTHON, else .venv in this folder, else the .venv of a GI_Dashboard folder beside it.
PYTHON="${GI_PLACE_PYTHON:-.venv/bin/python}"
if [[ -z "${GI_PLACE_PYTHON:-}" && ! -x "$PYTHON" && -x ../GI_Dashboard/.venv/bin/python ]]; then
  PYTHON=../GI_Dashboard/.venv/bin/python
fi
if ! command -v "$PYTHON" >/dev/null; then
  echo "Python not found at $PYTHON. Create .venv (see README, Setup) or set GI_PLACE_PYTHON." >&2
  exit 1
fi
exec "$PYTHON" -m unittest discover -s tests -t . -v "$@"
