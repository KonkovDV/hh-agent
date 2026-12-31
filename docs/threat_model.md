# Модель угроз Dolev-Yao для протокола мандатов (`MandateAuthority`)

Связанные документы: [безопасность](../SECURITY.md), [ограничения](../LIMITS.md), [ADR-001](adr/ADR-001-verdict-ownership-and-notary-off-equals-on.md), [ADR-002](adr/ADR-002-hitl-dual-guard-and-signed-mandates.md), [глава 25](25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md).

## 1. Область анализа

Документ описывает формальную модель угроз **Dolev-Yao** для двух протоколов авторизации в [`src/hh_agent/safety/mandate_outbox.py`](../src/hh_agent/safety/mandate_outbox.py):

1. одноразового поштучного мандата одобрения `ApprovalMandate` (`MandateAuthority.issue` / `verify_and_consume`);
2. корневого бюджетного конверта облачного агента `PolicyEnvelopeMandate` (`issue_policy_envelope` / `verify_policy_envelope` / `derive_child_mandate`).

## 2. Способности противника (Adversary Model)

Противник `𝒜` может:

- перехватывать, задерживать, дублировать и пересылать ранее выданные мандаты и HTTP/MCP-запросы;
- изменять текст сопроводительного письма, `draft_revision`, `resume_id`, `vacancy_id` или сумму предложения после одобрения человеком;
- внедрять косвенный prompt injection в текст вакансии (`OWASP LLM01`) с попыткой вынудить LLM одобрить или переписать письмо;
- подменять часы (в рамках проверки срока `expires_at`), вызывать API без `MandateAuthority` (`mandate_authority=None`) или с изменённым профилем кандидата;
- вызывать `verify_and_consume` повторно с поддельной подписью, пытаясь «сжечь» чужой `nonce` (DoS).

## 3. Свойства безопасности и доказательства по построению

| Свойство | Угроза Dolev-Yao | Гарантия в коде | Место реализации |
|---|---|---|---|
| **Неподделываемость (Unforgeability)** | `𝒜` генерирует или модифицирует поля мандата / конверта без ключа `K` | HMAC-SHA256 поверх канонизации **RFC 8785 (JCS)**; минимальная длина ключа `32` байта (`WEAK_SIGNING_KEY`); сравнение подписи через Unicode-safe `safe_equal_str()` (`hmac.compare_digest`) | `MandateAuthority._compute_signature`, `_compute_envelope_signature` |
| **Защита от повтора (Replay-resistance)** | `𝒜` повторно отправляет перехваченный валидный `ApprovalMandate` | Одноразовый `nonce = secrets.token_hex(16)` атомарно гасится в SQLite (`consume_nonce(nonce) is True`); повтор возвращает `NONCE_REPLAYED`. Проверка подписи, срока, текста и ревизии выполняется **до** вызова `consume_nonce`, поэтому невалидная попытка не «сжигает» легитимный `nonce` | `MandateAuthority.verify_and_consume`, `storage_sqlite.py` |
| **Привязка к содержимому и версии** | `𝒜` подменяет письмо, `draft_revision` или факты профиля после подписи | `cover_letter_sha256` проверяет SHA-256 полного текста (`COVER_LETTER_TAMPERED`); `draft_revision` привязывает одобрение к снимку карточки (`DRAFT_REVISION_MISMATCH`); `PolicyEnvelopeMandate` привязан к `compute_profile_ledger_sha256(profile)` (`LEDGER_FINGERPRINT_MISMATCH`) | `verify_and_consume`, `verify_policy_envelope` |
| **Ограничение срока и квот** | `𝒜` задерживает мандат или пытается превысить бюджет облачного агента | Строгая проверка `ref >= expires_dt` (`MANDATE_EXPIRED` / `ENVELOPE_EXPIRED`), потолок `ttl_hours <= 168`, жёсткие лимиты `used_daily >= max_daily_dispatches` и `used_total >= max_total_dispatches` | `issue_policy_envelope`, `derive_child_mandate` |
| **Fail-closed при отсутствии полномочий / неопределённости** | Вызов одобрения без `MandateAuthority`, при `UNKNOWN` или после вето нотариуса | Явный `mandate_authority=None` поднимает `MandateError("MANDATE_AUTHORITY_MISSING")`; `deterministic_score=None` даёт `ENVELOPE_ABSTAIN_UNKNOWN`; `notary_passed=False` даёт `NOTARY_VETOED`; `is_revoked=True` даёт `ENVELOPE_REVOKED` | `pipeline.py`, `derive_child_mandate` |

## 4. Граница доверия и то, что НЕ входит в модель угроз

- **Локальный доступ на запись к файлу SQLite или ключу `K`:** процесс или пользователь, имеющий права записи на рабочую базу и ключ подписи, может согласованно переписать и состояние, и журнал, и таблицу `consumed_nonces`. Защита от такого противника требует внешнего хранения контрольного корня Меркла.
- **Атаки по побочным каналам (timing/power side-channels):** сравнение подписей HMAC-SHA256 и токенов выполняется в постоянном времени (`hmac.compare_digest`), однако отдельная pure-stdlib реализация **RFC 8032 Ed25519** в `vc_eddsa_jcs.py` не является constant-time (отражено в [LIMITS.md](../LIMITS.md)).
- **Истинность внешних данных:** криптографическая привязка гарантирует неизменность одобренного текста и фактов профиля, но не проверяет достоверность записей, внесённых самим кандидатом (`self_declared`).

## 5. Проверка инвариантов

- Исчерпывающий BFS по 16-состоятельному FSM и автомату продукта `(state, mandate_consumed, quota_deducted)`: `tests/test_fsm_model_check.py`.
- Граничные мутации мандатов, нотариуса и JCS: `python scripts/check_mutations.py`.
- Регрессионные проверки подделки, повтора и отсутствующего `MandateAuthority`: `tests/test_security_audit_hardening_v130.py`, `tests/test_personal_career_os_a2a_2027.py`.
