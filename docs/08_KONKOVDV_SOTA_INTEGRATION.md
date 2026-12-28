---
title: "08. Интеграция лучших SOTA-решений из репозиториев KonkovDV"
doc_id: "08"
status: active
version: "1.0.0"
last_updated: "2026-12-26"
---

[← Карта документов](README.md) · [README](../README.md) · [← 07](07_PRECISION_FIRST_STRATEGY_2026_2028.md) · [09 →](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md)

# Интеграция лучших SOTA-решений из репозиториев `github.com/KonkovDV` (`hh-agent v0.6.0`)

На 26.12.2026 выполнен аудит **всех 35 репозиториев** аккаунта `github.com/KonkovDV` (публичных и приватных, через `gh` CLI и локальные чекауты). В `hh-agent v0.6.0` отобраны и перенесены **8 ортогональных SOTA-механизмов** на чистом **Python 3.12 stdlib** без добавления обязательных внешних зависимостей.

---

## 1. Архитектура 8 новых SOTA-подсистем

```mermaid
flowchart TD
    IN["Входящие вакансии и политика"] --> NOT["Notary (safety/notary.py): fail-closed, OFF == ON"]
    NOT --> PLAN["OnlineQuotaAllocator (Dual Mirror Descent + Prefix Guard)"]
    PLAN --> REC["ActionableRecourseEngine + MonotonicityCertificate"]
    REC --> CHAT["EmployerChatCoPilot + ClaimVerifier (Svod) + OutputLeakGuard (Poruchenie)"]
    CHAT --> CLR["SQLite clarifications (self-enriching loop)"]
    PLAN --> MND["MandateAuthority (HMAC-SHA256 + nonce) + Outbox (Vesta)"]
    MND --> LOG["SQLite state_events + JCS (RFC 8785) + Merkle Tree (RFC 6962/9162)"]
    NOT --> SARIF["OASIS SARIF 2.1.0"]
    LOG --> INTOTO["in-toto Statement v1 (unsigned_digest_receipt)"]
    GOV["BANNED_CLAIMS.txt + scripts/lint_claims.py + AST-тесты изоляции"] --> NOT
```

| № | SOTA-механизм | Источник (`KonkovDV`) | Реализация в `hh-agent` | Закрываемый риск |
|---|---|---|---|---|
| 1 | RFC 8785 JCS + RFC 6962/9162 Binary Merkle Tree | `Mandat` (`jcs.py`, `merkle.py`) | [jcs_merkle.py](../src/hh_agent/safety/jcs_merkle.py), [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) | Короткое `log2(n)`-доказательство включения одной записи аудита без выдачи всего журнала |
| 2 | Signed Zero-PII Approval Mandate + Transactional Outbox | `Poruchenie` (`mandate.py`), `Vesta` | [mandate_outbox.py](../src/hh_agent/safety/mandate_outbox.py), [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py) | Подмена письма после аппрува, повтор nonce, дубли при сбое отправки |
| 3 | Independent Fail-Closed Notary + `OFF == ON` reducer | `SynAPS-RepairFlow` (`checker.py`), `AeroBIM` (`package_outcome.py`) | [notary.py](../src/hh_agent/safety/notary.py) | Смешение advisory-подсказок LLM с детерминированным вердиктом допуска |
| 4 | Online Dual Mirror Descent + Prefix Guard + Recourse + Monotonicity | `provable-credit` (`online.py`, `recourse.py`, `verify.py`) | [online_quota.py](../src/hh_agent/application/online_quota.py) | Перерасход квоты на волне спроса, советы по неизменяемым полям, скрытая немонотонность |
| 5 | Claim-Level Paraphrase Verifier | `Svod` (`verify.py`) | [claim_verifier.py](../src/hh_agent/application/claim_verifier.py) | Инверсия ограничений (`POLARITY_FLIP`), выдуманные числа, усилители, потеря оговорок |
| 6 | Output Leak Guard (с нормализацией омоглифов/zero-width) | `Poruchenie` (`guard.py`) | [claim_verifier.py](../src/hh_agent/application/claim_verifier.py), [chat_copilot.py](../src/hh_agent/application/chat_copilot.py) | Утечка имён MCP-инструментов, служебных кодов, фишинговых ссылок |
| 7 | Self-Enriching Clarifications Loop | `Svod` (`loop.py`) | [storage_sqlite.py](../src/hh_agent/infrastructure/storage_sqlite.py), [chat_copilot.py](../src/hh_agent/application/chat_copilot.py) | Повторные вопросы кандидату на одну и ту же тему вне `evidence_facts` |
| 8 | OASIS SARIF 2.1.0 + in-toto Statement v1 + Governance / AST | `AeroBIM` (`sarif_export.py`, `in_toto_attestation.py`), `Mandat` (`lint_claims.py`), `DeftSort` | [attestation_export.py](../src/hh_agent/interfaces/attestation_export.py), [lint_claims.py](../scripts/lint_claims.py), [test_architecture_boundaries.py](../tests/test_architecture_boundaries.py) | Рассинхрон версий/заявлений, тихая подмена файлов ревью, нарушение границ слоёв |

---

## 2. Полный реестр 35 репозиториев `github.com/KonkovDV`

| Репозиторий | Статус | Что взято (v0.3–v0.6) или почему не перенесено |
|---|---|---|
| `AeroBIM` | Перенесено (v0.6) | Fail-closed редьюсер `OFF == ON`, OASIS SARIF 2.1.0 (`ADR-001`), in-toto Statement v1 |
| `Mandat` | Перенесено (v0.3, v0.6) | `PalermoVetoGate`/SSRF (v0.3), RFC 8785 JCS, RFC 6962/9162 Merkle Tree, фикс K-01 (`compare_digest` по UTF-8), `BANNED_CLAIMS.txt` + `lint_claims.py` |
| `Svod` | Перенесено (v0.6) | `ClaimVerifier` (polarity/numbers/boosters/qualifiers) и self-enriching loop `clarifications` |
| `Poruchenie` | Перенесено (v0.6) | `MandateAuthority` (HMAC-SHA256 + `consume_nonce` после проверки), `OutputLeakGuard` |
| `provable-credit` | Перенесено (v0.6) | Dual Mirror Descent + Prefix Guard, `ActionableRecourseEngine` (mutable-only), `MonotonicityCertificate` |
| `Vesta` | Перенесено (v0.6) | Паттерн `outbox_events` (`PENDING` → `DISPATCHED` / `DEAD_LETTER` с `idempotency_key`) |
| `SynAPS-RepairFlow` | Перенесено (v0.6) | Независимый нотариус без импорта `application.*` с русскими `suggested_relaxation` |
| `DeftSort` | Перенесено (v0.6) | AST-тесты границ слоёв (`test_architecture_boundaries.py`) вместо проверки комментариев |
| `OMEGA-MATH` | Перенесено (v0.6) | Проверка синхронности версий `pyproject.toml == mcp_server.py` в `lint_claims.py` |
| `Etalon` | Перенесено (v0.6) | Governance `no-skips` + пример `CLAIMS_REGISTRY.md` и профиль биоинформатика |
| `Provero` | Перенесено (v0.3) | SHA-256 хэш-цепочка `state_events` и защита целостности журнала |
| `fsp-talent` | Перенесено (v0.3–v0.4) | Валидация ИНН ФНС, CSV-safe экспорт, zero-PII W3C VC-стиль, идеи объяснимого матчинга |
| `SynAPS`, `SynAPS-ProgramPlan`, `SynAPS-GridPlan`, `SynAPS-MobiRoute`, `SynAPS-MobiRoute-old` | Осознанно вне ядра | OR-Tools CP-SAT / ALNS / Rust-нативные оптимизаторы расписаний — избыточны для stdlib MVP |
| `Kontur` | Осознанно вне ядра | Камеральная сверка ПД/РД/ИД (FastAPI/React/PDF) |
| `OpenRebar` | Осознанно вне ядра | Расчёт армирования плит (.NET 8/10, DXF, Revit) |
| `InvaRadar`, `expds-koz3` | Осознанно вне ядра | Спутниковая/лидарная сегментация и LightGBM/Rust |
| `RailBreak` | Осознанно вне ядра | ROS 2 Humble / C++17 резервная одометрия трамвая |
| `hod-mysli-2026-alphabet` | Осознанно вне ядра | Формальная математика (Lean 4 / AVX-512 / CUDA) |
| `DatsEscape`, `Snow` | Идеи учтены (v0.2) | Паттерны `pacing`/backoff/rest/safety harness; игровые боты вне домена HH |
| `Lime` | Архитектурный референс | Blueprint H0–H5 эволюции AI-бэкенда |
| `Synergy`, `rightrack`, `demo`, `SynAPS-SignPlan`, `drillguard-os` | Вне домена | PWA/HTML презентации, портфель и тренажёры |
| `wellguard-os`, `open-integrity-twin`, `brinevalue-os` | Вне домена | Промышленная телеметрия / гидрохимия (домен нефти и газа) |
| `Dobroe-litso` | Пустой | Приватный репозиторий без содержимого |

---

## 3. Фактические результаты верификации CLI (`hh-agent v0.6.0`)

Команды выполнены из корня репозитория на Python 3.12.10:

- **`python scripts/lint_claims.py`**:
  ```text
  LINT_CLAIMS OK: шаблонов=9, версии синхронны, пропущенных тестов=0
  ```
- **`audit-merkle --db outputs/demo.db --event-id 1`**:
  - `tree_size`: `10`
  - `merkle_root_sha256`: `b61030c94cf306336b8a06e958106a31b662593a9e70de2c15a4b2018ad64391`
  - `inclusion_proof.leaf_index`: `0`, длина пути `proof`: `4` хэша (`log2(10)`).
- **`recourse --vacancy-id osint_csp_data --vacancies data/fixtures/sample_vacancies_osint.json --profile data/fixtures/candidate_profile.example.json`**:
  - `initial_score`: `0.4156`, `target_score`: `0.75`, `feasible`: `false`, `projected_score`: `0.4156`, `immutable_blockers`: `["SENIORITY_GAP (penalty=-0.14)"]`.
- **`notary-check --vacancies data/fixtures/sample_vacancies_osint.json --policy config/config.example.toml`**:
  - `outcome`: `REVIEW_REQUIRED`, `passed`: `true`, `checked_items`: `6`, `advisory_ignored_for_verdict`: `true`; сработало `TEST_OR_EXTERNAL_REQUIRES_HITL` для `osint_csp_bio`.
- **`export-sarif --profile data/fixtures/candidate_profile.example.json --db outputs/demo.db --out outputs/audit.sarif.json`**:
  - `SARIF 2.1.0 экспортирован: outputs/audit.sarif.json (findings=2, diagnostics=1)`.
- **`attest-bundle --dir outputs/review_queue --db outputs/demo.db --out outputs/attestation.intoto.json`**:
  - `in-toto Statement v1 сохранён: outputs/attestation.intoto.json (subjects=4)`.
- **`clarify --db outputs/demo.db --question "Работаете ли вы с Apptainer?" --answer "Да, запускал контейнеры Apptainer/Singularity на кластере Slurm."`**:
  - `clarification_id`: `CLR-AA5DBCFF`, `active`: `true`.

> **Граница утверждений:** `in-toto Statement v1` в v0.6.0 имеет честный статус `unsigned_digest_receipt` (контроль целостности SHA-256 без CA/KMS криптоподписи); `MandateAuthority` использует локальный симметричный ключ `HMAC-SHA256`, а не КЭП по 63-ФЗ.
