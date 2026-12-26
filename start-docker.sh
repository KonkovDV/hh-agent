#!/usr/bin/env bash
# One-click hardened Docker launcher for hh-agent v1.1.0 (Career OS Web UI + co-hosted MCP).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created local .env from .env.example (gitignored)."
fi

if ! grep -Eq '^HH_AGENT_MCP_TOKEN=.+' .env; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(16))')"
  # Drop any empty assignment first
  grep -Ev '^[[:space:]]*HH_AGENT_MCP_TOKEN[[:space:]]*=[[:space:]]*$' .env > .env.tmp || true
  mv .env.tmp .env
  printf 'HH_AGENT_MCP_TOKEN=%s\n' "$TOKEN" >> .env
  echo "Generated random HH_AGENT_MCP_TOKEN and saved it in .env (value not printed)."
fi

SERVICES=(hh-agent-web)
PROFILE_ARGS=()
if [ "${1:-}" = "--with-telegram" ]; then
  PROFILE_ARGS=(--profile telegram)
  SERVICES+=(hh-agent-bot)
fi

docker compose -f deploy/docker-compose.yml "${PROFILE_ARGS[@]}" up -d --build --wait "${SERVICES[@]}"
curl -fsS http://127.0.0.1:8787/health
echo ""
echo "Control Center UI : http://127.0.0.1:8787/"
echo "Co-hosted MCP     : http://127.0.0.1:8787/mcp (Authorization: Bearer <HH_AGENT_MCP_TOKEN from .env>)"
echo "A2A Agent Card    : http://127.0.0.1:8787/.well-known/agent.json"
