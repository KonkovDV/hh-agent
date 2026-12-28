# Безопасность hh-agent

[README](README.md) · [English](README.en.md) · [Границы](LIMITS.md) · [Поддержка](SUPPORT.md) · [AGENTS](AGENTS.md) · [ADR](docs/adr/README.md)

Локальные настройки и профиль содержат чувствительные данные. Раздавайте доступ к панели, базе и журналам только доверенным пользователям. Пример конфигурации и учебные данные входят в образ Docker. Рабочие настройки передаются при запуске.

## Матрица угроз и защит

| # | Угроза | Реализованная защита | Проверка |
|---|---|---|---|
| 1 | Path Traversal в именах файлов карточек (`../../evil`) | `safe_slug()` + `safe_artifact_path()` (`is_relative_to`) | `tests/test_red_team.py` |
| 2 | SSRF и трансграничная передача ПДн (152-ФЗ ст. 12) | DNS-rebinding-safe `ensure_safe_url()` + `RU_LLM_ALLOWLIST_HOSTS` | `tests/test_red_team.py` |
| 3 | OWASP LLM01 Indirect Prompt Injection в описании вакансии | `detect_prompt_injection()` + `PalermoVetoGate` + `quote_names_criterion()` | `tests/test_red_team.py` |
| 4 | ReDoS в пользовательских regex-фильтрах | `validate_safe_regex()` (длина + вложенные квантификаторы) | `tests/test_red_team.py` |
| 5 | Подмена журнала аудита `state_events` | SHA-256 hash-chain + RFC 8785 JCS + RFC 6962/9162 Merkle-доказательства включения, CLI `verify-audit`, `audit-merkle` | `tests/test_red_team.py`, `tests/test_konkovdv_sota.py` |
| 6 | Split-brain состояния и повторная отправка | ACID `commit_transition_atomic`, `MandateAuthority` (HMAC-SHA256 + `nonce`), `outbox_events`, `verify-consistency` | `tests/test_konkovdv_sota.py`, `tests/test_deep_seams.py` |
| 7 | Зависимость вердикта от LLM/советующего слоя | Независимый нотариус `safety/notary.py` (изолирован от `application`, инвариант `OFF == ON`) | `tests/test_architecture_boundaries.py`, `tests/test_konkovdv_sota.py` |
| 8 | OWASP CSV Formula Injection и XSS в HTML-отчётах | `csv_safe_cell()`, полное `html.escape(..., quote=True)` в резюме и канбан-доске, строгий CSP на GitHub Pages | `tests/test_red_team.py`, `tests/test_ksobesu_and_radar_sota.py`, `scripts/verify_site.py` |
| 9 | Утечка ПДн, секретов и служебных кодов | `PIIRedactor`, `OutputLeakGuard` (письма и чат), Zero-PII `state_events`, `purge_expired_data` и crypto-shredding `retention_hmac_key` | `tests/test_cover_letter_and_chat.py`, `tests/test_deep_seams.py` |
| 10 | Нарушение границ слоёв и небезопасные вызовы (`eval`/`exec`/`subprocess`) в `src/` | AST-тест `tests/test_architecture_boundaries.py` и `scripts/lint_claims.py` | `tests/test_architecture_boundaries.py` |
| 11 | DNS-rebinding и неавторизованный доступ к MCP HTTP | Проверка `Host` (`421` против DNS-rebinding), проверка `Origin`, обязательный `Mcp-Session-Id` (`404` при отсутствии/невалидности), отклонение JSON-RPC batch (`400`), `GET /mcp -> 405`, fail-closed Bearer-токен для не-loopback хостов, Unicode-safe `safe_equal_str`, таймаут `15.0s`, лимит тела 16 МиБ, Zero-PII ресурсы, `readOnlyHint=true` | `tests/test_mcp_agents.py`, `tests/test_security_audit_hardening_v130.py` |
| 12 | CSRF / XSS / неавторизованный доступ в Web Control Center | Строгий CSP без inline `<script>`, безопасные DOM API без `innerHTML`, проверка `Host` (`421`), `Origin`, `X-HH-Agent-CSRF` (`safe_equal_str`), таймаут `15.0s`, fail-closed Bearer-токен для не-loopback хостов (включая Docker `--host 0.0.0.0`), безопасный `500 Internal server error` | `tests/test_live_operations_v100.py`, `tests/test_security_audit_hardening_v130.py` |
| 13 | Подделка одобрений и утечка токена в Telegram HITL | Изоляция по `TG_ADMIN_CHAT_ID` и `TG_ADMIN_USER_ID` (`from.id`), запрет approval-кнопок и `/approve` в группах, одноразовые callback nonce (`ok:<nonce>`/`no:<nonce>`) через `safe_equal_str`, `_poll_lock` (`AlreadyRunningError`), маскирование `bot_token` в текстах ошибок | `tests/test_live_operations_v100.py`, `tests/test_security_audit_hardening_v130.py` |
| 14 | HTTP Response Splitting и полиномиальный ReDoS в парсере зарплаты | `sanitize_http_header()` отклоняет CR/LF/NUL в заголовках обоих HTTP-серверов, `MCP-Protocol-Version` ограничен allowlist; регулярные выражения рублёвой вилки в `TelegramVacancyParser` линейны без перекрывающихся пробельных квантификаторов | `tests/test_security_hardening_v170.py` |

## Проверка целостности и приватности (152-ФЗ)

```bash
python -m hh_agent verify-audit --db outputs/hh_agent.db
python -m hh_agent verify-consistency --db outputs/hh_agent.db
python -m hh_agent audit-merkle --db outputs/hh_agent.db --event-id 1
python -m hh_agent attest-bundle --dir outputs/review_queue --db outputs/hh_agent.db --out outputs/attestation.intoto.json
python -m hh_agent purge --db outputs/hh_agent.db --retention-days 14
```

`PIIRedactor` редактирует ФИО, email, телефон и ссылки до обращения к внешним LLM и до записи в Merkle-лог; `purge_expired_data` поддерживает crypto-shredding ключа `retention_hmac_key` без нарушения хэш-цепочки.

Сохраняйте контрольный корень журнала вне рабочей базы, если нужно сравнивать его с предыдущим состоянием. Контрольные суммы файлов не подтверждают личность издателя.

## Транспорт и выпуск

Мост MCP принимает HTTP только на loopback. Удалённому серверу требуется HTTPS. Перенаправления отключены. Для stdio и HTTP действует предел 16 МиБ на сообщение. Чтение обрывается при неоднозначном размере или незавершённом кадре с `Content-Length`. Прокси и сетевые правила остаются ответственностью оператора.

Фильтр адресов дополнительно блокирует `100.100.100.200` и `fd00:ec2::254` при разрешённых частных сетях. Назначение адресов описано в [документации облачных провайдеров, пункты 25 и 26](docs/sources.csv). Список не охватывает произвольные внутренние службы.

[Проверка выпуска](docs/release.md) описывает контрольные суммы, раздельные права задач, подписанное происхождение сборки и ограничения этой проверки.

## Сообщение об уязвимостях

Не публикуйте уязвимости, OAuth-токены или реальные персональные данные в публичных issue и pull request. Сообщайте мейнтейнеру приватным каналом через [GitHub Security Advisories](https://github.com/KonkovDV/hh-agent/security/advisories/new) с описанием версии, шагов воспроизведения и оценки влияния.
