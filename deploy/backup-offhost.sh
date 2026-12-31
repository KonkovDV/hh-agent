#!/usr/bin/env bash
# Шифрует проверенный ежедневный ZIP-бэкап локально (ключ вне тома).
# Сетевая выгрузка ВЫКЛЮЧЕНА по умолчанию (opt-in через OFFHOST_UPLOAD_MODE=scp|restic).
set -euo pipefail
umask 077

SRC_ZIP=""
BACKUP_DIR=""
OUT_DIR=""
TOOL="age"
UPLOAD_MODE="${OFFHOST_UPLOAD_MODE:-none}"

while (( $# > 0 )); do
  case "$1" in
    --file) SRC_ZIP="${2:-}"; shift 2 ;;
    --backup-dir) BACKUP_DIR="${2:-}"; shift 2 ;;
    --out-dir) OUT_DIR="${2:-}"; shift 2 ;;
    --tool) TOOL="${2:-}"; shift 2 ;;
    *)
      echo "Неизвестный параметр: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$SRC_ZIP" && -n "$BACKUP_DIR" ]]; then
  SRC_ZIP="$(ls -1t "$BACKUP_DIR"/hh-agent-daily-v1/day-*.zip "$BACKUP_DIR"/day-*.zip 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$SRC_ZIP" || ! -f "$SRC_ZIP" ]]; then
  echo "Укажите существующий проверенный ZIP через --file или --backup-dir." >&2
  exit 2
fi
if [[ -z "$OUT_DIR" ]]; then
  echo "Укажите каталог назначения через --out-dir." >&2
  exit 2
fi
if [[ "$TOOL" != "age" && "$TOOL" != "openssl" ]]; then
  echo "Поддерживаются только --tool age или --tool openssl." >&2
  exit 2
fi

check_key_outside_volume() {
  local key_path="$1"
  local resolved_key resolved_src resolved_out
  resolved_key="$(realpath "$key_path")"
  resolved_src="$(dirname "$(realpath "$SRC_ZIP")")"
  resolved_out="$(mkdir -p "$OUT_DIR" && realpath "$OUT_DIR")"
  case "$resolved_key" in
    /home/hhagent/outputs/*|"$resolved_src"/*|"$resolved_out"/*)
      echo "Ключ шифрования должен храниться вне рабочего тома и каталога копий." >&2
      exit 1
      ;;
  esac
}

# 1. Обязательная проверка восстановления ДО шифрования и выгрузки.
hh-agent verify-backup --file "$SRC_ZIP" >/dev/null

mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"
BASENAME="$(basename "$SRC_ZIP")"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

# 2. Шифрование at-rest с раздельным хранением ключа.
if [[ "$TOOL" == "age" ]]; then
  OUT_FILE="${OUT_DIR}/${BASENAME}.${STAMP}.age"
  if [[ -n "${AGE_RECIPIENT:-}" ]]; then
    age -r "$AGE_RECIPIENT" -o "$OUT_FILE" "$SRC_ZIP"
  elif [[ -n "${AGE_RECIPIENT_FILE:-}" && -f "$AGE_RECIPIENT_FILE" ]]; then
    check_key_outside_volume "$AGE_RECIPIENT_FILE"
    age -R "$AGE_RECIPIENT_FILE" -o "$OUT_FILE" "$SRC_ZIP"
  else
    echo "Задайте AGE_RECIPIENT или AGE_RECIPIENT_FILE (вне тома данных)." >&2
    exit 2
  fi
else
  OUT_FILE="${OUT_DIR}/${BASENAME}.${STAMP}.enc"
  if [[ -z "${BACKUP_PASSPHRASE_FILE:-}" || ! -f "$BACKUP_PASSPHRASE_FILE" ]]; then
    echo "Задайте BACKUP_PASSPHRASE_FILE (вне тома данных)." >&2
    exit 2
  fi
  check_key_outside_volume "$BACKUP_PASSPHRASE_FILE"
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
    -in "$SRC_ZIP" -out "$OUT_FILE" -pass "file:${BACKUP_PASSPHRASE_FILE}"
fi

chmod 600 "$OUT_FILE"
sha256sum "$OUT_FILE" > "${OUT_FILE}.sha256"
chmod 600 "${OUT_FILE}.sha256"

# 3. Выгрузка на внешний хост — строго opt-in (по умолчанию без сети).
case "$UPLOAD_MODE" in
  none|"")
    echo "Локальная шифрованная копия создана без сетевой выгрузки (OFFHOST_UPLOAD_MODE=none)."
    ;;
  scp)
    if [[ -z "${OFFHOST_SCP_TARGET:-}" ]]; then
      echo "Для OFFHOST_UPLOAD_MODE=scp требуется OFFHOST_SCP_TARGET." >&2
      exit 2
    fi
    scp -p "$OUT_FILE" "${OUT_FILE}.sha256" "$OFFHOST_SCP_TARGET"
    echo "Шифрованная копия и контрольная сумма отправлены через scp."
    ;;
  restic)
    if [[ -z "${RESTIC_REPOSITORY:-}" ]]; then
      echo "Для OFFHOST_UPLOAD_MODE=restic требуется RESTIC_REPOSITORY." >&2
      exit 2
    fi
    restic backup "$OUT_FILE" "${OUT_FILE}.sha256"
    echo "Шифрованная копия добавлена в репозиторий restic."
    ;;
  *)
    echo "Неизвестный режим выгрузки OFFHOST_UPLOAD_MODE: ${UPLOAD_MODE}" >&2
    exit 2
    ;;
esac
