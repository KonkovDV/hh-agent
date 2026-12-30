#!/usr/bin/env bash
# bash deploy/deploy-vps.sh hh.example.ru
set -euo pipefail
umask 077

cd "$(dirname "$0")/.."

if (( $# > 1 )) || [[ -n "${DOMAIN:-}" && $# == 1 && "${1:-}" != "$DOMAIN" ]]; then
  echo "Укажите один домен аргументом или через DOMAIN." >&2
  exit 2
fi
export DOMAIN="${1-${DOMAIN:-}}"
label='[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
if (( ${#DOMAIN} > 253 )) || [[ ! "$DOMAIN" =~ ^($label\.)+[a-zA-Z]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]]; then
  echo "Укажите домен без схемы, порта и пути. Пример — bash deploy/deploy-vps.sh hh.example.ru" >&2
  exit 2
fi

if [[ -L .env || ( -e .env && ! -f .env ) ]]; then
  echo ".env должен быть обычным файлом." >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  cp .env.example .env
fi
chmod 600 .env

PYTHONPATH=src python3 -B - <<'PY'
import sys
if sys.version_info < (3, 12):
    sys.exit("Для подготовки .env нужен Python 3.12 или новее.")
from hh_agent.infrastructure.agent_connect import ensure_env_mcp_token

created, _ = ensure_env_mcp_token(".env")
if created:
    print("Для доступа к панели и MCP создан HH_AGENT_MCP_TOKEN в .env.")
PY

docker compose -f deploy/docker-compose.https.yml --env-file .env up -d --build --wait --wait-timeout 120
echo "Контейнеры запущены. Проверьте сертификат и https://${DOMAIN}/health перед подключением клиентов."
echo "  hh-agent connect-agents --url https://${DOMAIN}/mcp --env-file .env"
