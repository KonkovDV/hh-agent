# Security Policy (`hh-agent v0.10.0`)

`hh-agent` — комплаентный **HITL Assisted Co-Pilot** для работы с вакансиями `hh.ru`. Проект принципиально не содержит кода обхода CAPTCHA, anti-bot систем, stealth-патчинга браузеров, спуфинга `User-Agent`, реверс-инжиниринга приватных API, live-подсказок на собеседованиях или фабрикации опыта.

## Матрица угроз и защит

| # | Угроза | Реализованная защита | Проверка |
|---|---|---|---|
| 1 | Path Traversal в именах файлов карточек (`../../evil`) | `safe_slug()` + `safe_artifact_path()` (`is_relative_to`) | `tests/test_red_team.py` |
| 2 | SSRF и трансграничная передача ПДн (152-ФЗ ст. 12) | DNS-rebinding-safe `ensure_safe_url()` + `RU_LLM_ALLOWLIST_HOSTS` | `tests/test_red_team.py` |
| 3 | OWASP LLM01 Indirect Prompt Injection в описании вакансии | `detect_prompt_injection()` + `PalermoVetoGate` + `quote_names_criterion()` | `tests/test_red_team.py` |
| 4 | ReDoS в пользовательских regex-фильтрах | `validate_safe_regex()` (длина + вложенные квантификаторы) | `tests/test_red_team.py` |
| 5 | Подмена журнала аудита `state_events` | SHA-256 hash-chain + RFC 8785 JCS + RFC 6962/9162 Merkle-доказательства включения, CLI `verify-audit`, `audit-merkle` | `tests/test_red_team.py`, `tests/test_konkovdv_sota.py` |
| 6 | Split-brain состояния и повторная отправка | ACID `commit_transition_atomic`, `MandateAuthority` (HMAC-SHA256 + `nonce`), `outbox_events`, `verify-consistency` | `tests/test_konkovdv_sota.py`, `tests/test_deep_seams.py` |
| 7 | Зависимость вердикта от LLM/советующего слоя | Независимый нотариус `safety/notary.py` (изолирован от `application`, инвариант `OFF == ON`) | `tests/test_compliance_ast.py`, `tests/test_konkovdv_sota.py` |
| 8 | OWASP CSV Formula Injection и XSS в HTML-отчётах | `csv_safe_cell()`, полное `html.escape(..., quote=True)` в резюме и канбан-доске, строгий CSP на GitHub Pages | `tests/test_red_team.py`, `tests/test_ksobesu_and_radar_sota.py`, `scripts/verify_site.py` |
| 9 | Утечка ПДн, секретов и служебных кодов | `PIIRedactor`, `OutputLeakGuard` (письма и чат), Zero-PII `state_events`, `purge_expired_data` и crypto-shredding `retention_hmac_key` | `tests/test_cover_letter_and_chat.py`, `tests/test_deep_seams.py` |
| 10 | Нежелательные импорты / антибот в `src/` | AST-тест `tests/test_compliance_ast.py` и `scripts/lint_claims.py` | `tests/test_compliance_ast.py` |
| 11 | DNS-rebinding и неавторизованный доступ к MCP HTTP | Проверка `Origin`, fail-closed Bearer-токен для не-loopback хостов, `hmac.compare_digest`, лимит тела 16 МиБ, Zero-PII ресурсы, `readOnlyHint=true` | `tests/test_mcp_agents.py` |

## Сообщение об уязвимостях

Не публикуйте уязвимости, OAuth-токены или реальные персональные данные в публичных issue и pull request. Сообщайте мейнтейнеру приватным каналом через [GitHub Security Advisories](https://github.com/KonkovDV/hh-agent/security/advisories/new) с описанием версии, шагов воспроизведения и оценки влияния.
