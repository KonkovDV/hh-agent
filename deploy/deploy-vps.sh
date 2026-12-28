#!/usr/bin/env bash
# 1-командное развёртывание личного 24/7 HTTPS-сайта hh-agent на Ubuntu/Debian VPS.
# Пример: DOMAIN=hh.example.ru ./deploy/deploy-vps.sh
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ -z "${DOMAIN:-}" ]]; then
  echo "Укажите ваш домен: DOMAIN=hh.example.ru ./deploy/deploy-vps.sh" >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

if grep -qE '^HH_AGENT_MCP_TOKEN=[[:space:]]*$' .env; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  python3 - "$TOKEN" <<'PY'
import pathlib, re, sys
p = pathlib.Path(".env")
raw = p.read_text(encoding="utf-8")
p.write_text(re.sub(r"(?m)^HH_AGENT_MCP_TOKEN=\s*$", f"HH_AGENT_MCP_TOKEN={sys.argv[1]}", raw, count=1), encoding="utf-8")
PY
  chmod 600 .env
  echo "Сгенерирован новый HH_AGENT_MCP_TOKEN в .env (chmod 600; в stdout не выводится)."
fi

DOMAIN="$DOMAIN" docker compose -f deploy/docker-compose.https.yml --env-file .env up -d --build
echo "Готово! Откройте https://${DOMAIN}/ и подключите агентов:"
echo "  hh-agent connect-agents --url https://${DOMAIN}/mcp --env-file .env"
