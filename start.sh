#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python_bin=python3
if [[ -x .venv/bin/python ]]; then python_bin=.venv/bin/python; fi
args=(--port "${PORT:-8787}")
if [[ "${SEED_DEMO:-0}" == 1 ]]; then args+=(--demo); fi
exec "$python_bin" -X utf8 -B scripts/launch.py "${args[@]}" "$@"
