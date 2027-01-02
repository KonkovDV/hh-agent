# 31. Синтез SOTA-практик по репозиториям KonkovDV (2027)

[Карта документов](README.md) · [Открытые решения и Product Radar](30_OPEN_SOURCE_AND_PRODUCT_RADAR_SOTA_2027.md) · [Архитектура](../ARCHITECTURE.md) · [Реестр проверок](../CLAIMS_REGISTRY.md)

## Зачем этот документ

Сводка лучших инженерных и продуктовых практик из других открытых репозиториев KonkovDV, сверенных с текущим
состоянием `hh-agent`. Цель — переносить проверяемые идеи, а не копировать объём кода.

## Что взято из репозиториев

| Репозиторий | Сильные практики | Что уже есть в `hh-agent` | Что внедрено / рекомендовано |
|---|---|---|---|
| [`Mandat`](https://github.com/KonkovDV/Mandat) | Реестр утверждений с командой воспроизведения (`evidence.json` + `CLAIMS_REGISTRY.md`); вердикт выносят правила, не модель; офлайн-контур | `CLAIMS_REGISTRY.md`, `OFF == ON`, нотариус, `evidence-summary.json` на Pages | Сохранено; полезно расширять автоматическую проверку существования ссылок на тесты |
| [`AeroBIM`](https://github.com/KonkovDV/AeroBIM) | Fail-closed вердикты; `ABSTAIN` при расхождении двух чтений; e-process/sequential monitoring; Decimal-допуски; обязательные `evidence_refs`; capability matrix и честные ограничения | `NEEDS_CLARIFICATION`, нотариус, Decimal/целые рубли, `LIMITS.md`, SARIF/in-toto | В `hh-agent` уже есть `ABSTAIN`-эквиваленты; e-process пока не внедрён — кандидат в `sandbox_eval` |
| [`Kontur`](https://github.com/KonkovDV/Kontur) | Итоговый статус ставит только инспектор; отсутствие данных — не нарушение; таблица «какой тест держит инвариант» | HITL, `PAUSED_HUMAN_ACTION`, `REVIEW_REQUIRED`, `test_*_boundaries` | Использовать как образец при расширении `CLAIMS_REGISTRY` |
| [`Provero`](https://github.com/KonkovDV/Provero) | 21 правило с нормой и тестом; аудит-выборка с SHA-256-фиксацией («Жребий»); протокол с HMAC и привязкой к нескольким фактам | HMAC-мандаты, `outbox`, Merkle-журнал, `Worker/claim` | Жребий-аудит и HMAC-контракт — идеи для будущего расширения аудита |
| [`Svod`](https://github.com/KonkovDV/Svod) | Ответ/уточнение/человек решает код до LLM; 8 проверок каждого утверждения; отпечаток редакции у ответа | `ClaimVerifier`, `OFF == ON`, `build_human_oversight_log` | Взято в проверку: sentence-level fallback уже покрыт `ClaimVerifier` |
| [`Vesta`](https://github.com/KonkovDV/Vesta) | Event journal + outbox + dead-letter; approval gate для инструментов с внешними эффектами; `/health/ready` | WAL SQLite, `outbox_events`, `MandateAuthority`, HITL | Взято в проверку: read-only MCP и мандатные конверты сохраняем |
| [`OMEGA-MATH`](https://github.com/KonkovDV/OMEGA-MATH) | Реестр + triage + evidence bundles с checksum; подпись/принятие только именованным верификатором | `attestation_export.py`, in-toto, `export-oversight-log` | Взято в проверку: site `evidence-summary.json` и SHA-пины holdout |
| [`fsp-talent`](https://github.com/KonkovDV/fsp-talent) | Веса доказательств (тест/цитата/заявлено), LCB-оценка, recency decay, отказ от демографических признаков, W3C VC | `VerificationLevel`, факты, `resume_adapter`, VC | Рекомендовано: учитывать вес доказательства в ранжировании и публиковать источник веса |
| [`Poruchenie`](https://github.com/KonkovDV/Poruchenie) | Модель предлагает — программа считает и проверяет; `unknown` исход с восстановлением из журнала; одно замечание модели; журнал до вызова | `ClaimVerifier`, `UNCERTAIN`, `outbox`, `HITL` | Уже согласуется с `hh-agent`; полезно добавить журнал до внешнего вызова для MCP-клиентов |
| [`InvaRadar`](https://github.com/KonkovDV/InvaRadar) / [`Etalon`](https://github.com/KonkovDV/Etalon) | Воспроизводимость, границы данных, «наряд подписывает человек» | HITL, `LIMITS.md`, тесты | Подтверждает выбранный курс |

## Принятые в этой итерации изменения

- **Декомпозиция интерфейсов:** HTTP-обработчик локальной панели вынесен в
  `src/hh_agent/interfaces/web/handler.py`; статические JSON-схемы MCP-инструментов — в
  `src/hh_agent/interfaces/mcp_tool_schemas.py`. `web_dashboard.py` и `mcp_server.py` остаются
  тонкими фасадами с сохранением публичных реэкспортов.
- **Атрибуция и происхождение:** добавлены `NOTICE.md` (ESCO-RU CC BY 4.0 и внешние данные) и
  `PROVENANCE.md` (происхождение ключевых модулей и идей).
- **Проверка:** полный PR-гейт, тесты, mutation-score и проверка GitHub Pages обязательны перед merge.

## Что не переносится автоматически

Внешние паттерны (например, полный event-sourcing с Redis/Postgres, браузерный Playwright, платёжные
шлюзы) не копируются: `hh-agent` остаётся `stdlib`-ориентированным локальным помощником с
`dependencies = []` и явным HITL.

## Реализовано в p7 (библиотечные модули и экспресс-разбор)

- `application/sequential_eval.py` — anytime-valid e-process (беттинг-мартингейлы) для
  последовательной оценки доли положительных исходов; применяется вне TOST как дополнительный
  мониторинг. Проверяется `tests/test_sota_ideas_2027.py`.
- `application/audit_sampling.py` — взвешенная выборка без возвращения (Efraimidis-Spirakis) с
  воспроизводимым seed и SHA-256-обязательством; seed может задаваться будущим публичным
  значением, чтобы выбор нельзя было подстроить.
- `application/evidence_weighted.py` — веса доказательств навыков (тест/цитата/заявление) и
  `weighted_skill_coverage`; добавлено в экспресс-разбор (`express`) как объяснимый показатель.
