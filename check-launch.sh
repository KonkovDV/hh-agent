#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ -x ".venv/bin/python" ]]; then
  exec .venv/bin/python -m hh_agent doctor --live "$@"
fi
PYTHONPATH=src exec python3 -m hh_agent doctor --live "$@"
