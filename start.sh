#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Creating .venv (Python 3.12+)..."
  python3 -m venv .venv
  .venv/bin/python -m pip install -e . --no-deps
fi

.venv/bin/python -m hh_agent init
POLICY="config/config.local.toml"
PROFILE="data/private/candidate_profile.json"
DB="outputs/hh_agent.db"
PORT="${PORT:-8787}"

if [[ "${SEED_DEMO:-0}" == "1" && ! -f "$DB" ]]; then
  .venv/bin/python -m hh_agent demo --policy "$POLICY" --profile "$PROFILE" --db "$DB" --review-dir outputs/review_queue
fi

.venv/bin/python -m hh_agent doctor --policy "$POLICY" --profile "$PROFILE" --db "$DB"
echo "Starting hh-agent Control Center at http://127.0.0.1:${PORT}/ (MCP: /mcp)"
exec .venv/bin/python -m hh_agent serve --host 127.0.0.1 --port "$PORT" --policy "$POLICY" --profile "$PROFILE" --db "$DB" --with-mcp
