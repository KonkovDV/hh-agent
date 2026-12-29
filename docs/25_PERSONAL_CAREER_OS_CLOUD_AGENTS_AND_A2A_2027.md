---
title: "25. Personal Career OS, облачные агенты (Claude Duet, Dots, Muse, Grok Bot) и протокол A2A (2027–2028)"
doc_id: "25"
status: active
version: "1.13.0"
last_updated: "2026-12-29"
---

[← Карта документов](README.md) · [README](../README.md) · [← 24](24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md) · [Ограничения](../LIMITS.md)

# 25. Personal Career OS, облачные агенты и двусторонний протокол A2A (2027–2028)

Глава фиксирует архитектуру перехода `hh-agent` от утилиты разового поиска работы к **Персональной карьерной операционной системе (`Personal Career OS`)**, управляющей доказательной биографией специалиста на всём жизненном цикле карьеры в связке с постоянно живущими облачными агентскими компьютерами (`Anthropic Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) и прямым протоколом `Agent-to-Agent (A2A)`.

## 1. Четыре жизненных режима Personal Career OS (`career_os.py`)

Разовые скрипты автооткликов включаются только в момент потери работы. Персональная карьерная ОС сопровождает инженера непрерывно в четырёх режимах ([`src/hh_agent/application/career_os.py`](../src/hh_agent/application/career_os.py)):

| Режим (`CareerLifecycleMode`) | Когда применяется | Исходящий лимит/день | Входящий Zero-PII A2A | Порог апгрейда net RUB | Смысл работы ядра |
|---|---|---:|---|---:|---|
| `passive_radar` | Специалист работает (90% длительности карьеры) | `0` | Включён (стелс без ФИО/контактов) | `+25%` к базе | Мониторинг квартилей рынка, поиск 1 навыка с максимальным рычагом (`career-gap`), гигиена фактов |
| `selective_upgrade` | Работает, открыт к точечному переходу Tier-S | `3` | Включён (эскроу контактов) | `+15%` к базе | Снайперский отбор без риска деанонимизации перед текущим работодателем |
| `active_precision` | Активное окно смены работы | `18` | Включён | `100%` порога | Полный портфель под `PolicyEnvelopeMandate`, `VacancyInbox` и одноколоночный `.docx` |
| `calm_recovery` | Поиск после сокращения или при выгорании | `5` (`<= 45` мин) | Включён | `100%` порога (`>= МРОТ`) | Бережный темп, блокировка схем с оплатой от кандидата и репетиция интервью |

Запуск из терминала:

```bash
hh-agent career-os --mode passive_radar --current-net-rub 240000
hh-agent career-os --mode selective_upgrade --current-net-rub 240000
```

## 2. Интеграция с облачными агентскими VM (`Claude Duet`, `Dots`, `Muse`, `Grok Bot`)

Постоянно живущие облачные агенты (`Anthropic Claude Duet`, `OpenAI Dots`, `Meta Muse`, `xAI Grok Bot`) работают в собственных изолированных Linux-контейнерах и виртуальных машинах 24/7 даже при закрытом ноутбуке пользователя. Чтобы исключить галлюцинации опыта и бесконтрольное сжигание квот, `hh-agent` разделяет полномочия: облачный агент выступает планировщиком, курьером файлов и каналом уведомлений, а детерминированное ядро владеет `Master Fact Ledger`, расчётом НДФЛ 13–22%, трёхзначной логикой Клини и изолированным нотариусом `OFF == ON`.

Команда `hh-agent cloud-agent-config --platform all` генерирует `Zero-Secret` манифесты для всех четырёх платформ:

- **`claude-duet`** (Anthropic Claude Duet): периодический опрос со сравнением состояния (`scheduled_polling_baseline_state_diff`), утренняя сводка `Morning Brief` (`build_agent_morning_brief`, пропускающая неизменившиеся карточки по SHA-256 дайджесту) и привязка нативных HITL-ворот Duet к `MandateAuthority`;
- **`openai-dots`** (OpenAI Dots): асинхронная Linux-VM с атомарным сбросом `.part` → `.html`/`.md` в `VacancyInbox`, локальным отсевом просроченных `validThrough` без расхода токенов и сжатым триажем `express --compact`;
- **`meta-muse`** (Meta Muse Secure VM + Sentinel): эскалация в мессенджер строго по исключениям (`PAUSED_HUMAN_ACTION`, `PAUSED_CANDIDATE_ACTION`, `A2A_CONSENT_MANDATE_REQUIRED`, `UNCERTAIN`);
- **`xai-grok-bot`** (xAI Grok Bot): ролевое разделение 24 read-only инструментов MCP между тремя напарниками (`scout`, `analyst`, `prep_and_audit`) с `Privacy Mode (ZDR)` и авточтением `SKILL.md`.

## 3. Делегированные бюджетные мандаты-конверты (`PolicyEnvelopeMandate`)

В [`src/hh_agent/safety/mandate_outbox.py`](../src/hh_agent/safety/mandate_outbox.py) поштучный `MandateAuthority` расширен корневым конвертом `PolicyEnvelopeMandate` (до `168` часов). Владелец один раз подписывает по HMAC-SHA256 поверх канонизации **RFC 8785 (JCS)**:

1. платформу агента, список разрешённых `resume_id`, суточный и общий потолки отправок;
2. минимальный детерминированный балл `min_deterministic_score` и чистый зарплатный порог `min_net_salary_rub`;
3. канонический отпечаток доказательной базы `compute_profile_ledger_sha256(profile)`;
4. флаг `allow_auto_contact_release` (по умолчанию `False` — fail-closed).

Метод `derive_child_mandate(...)` выпускает дочерний одноразовый `ApprovalMandate` только при неизменном SHA-256 профиля (`LEDGER_FINGERPRINT_MISMATCH` при любой правке факта), конкретном балле без неопределённости Клини (`ENVELOPE_ABSTAIN_UNKNOWN` при `None`), зелёном вердикте нотариуса (`NOTARY_VETOED` при отказе) и соблюдении квот.

## 4. Чистая stdlib-криптография W3C VC 2.0 `eddsa-jcs-2022` (`vc_eddsa_jcs.py`)

Модуль [`src/hh_agent/safety/vc_eddsa_jcs.py`](../src/hh_agent/safety/vc_eddsa_jcs.py) реализует без сторонних пакетов:

- **RFC 8032 Ed25519** на скрученной кривой Эдвардса по модулю $2^{255}-19$ с проверкой каноничности точек, отклонением ключей малого порядка ($8A = \mathcal{O}$) и защитой от пластичности подписи ($0 \le S < L$);
- кодирование `multibase base58btc` (`z...`) и стандартных идентификаторов `did:key:z6Mk...` (`0xed01`);
- криптосюиту **W3C Verifiable Credentials 2.0 Data Integrity `eddsa-jcs-2022`** (`SHA-256(JCS(proofOptions)) || SHA-256(JCS(unsecuredDocument))`);
- fail-closed реестр доверенных эмитентов `TrustedIssuerRegistry` и проверку списка отзыва `revoked_ids`. Локальные черновики без подписи доверенного издателя сохраняют статус `unsigned_local_mvp` (`supportsW3CVerifiableClaims: False`), а самоподписанные кандидатом ключи отклоняются с кодом `UNTRUSTED_ISSUER`.

## 5. Четырёхфазный Zero-PII протокол `Agent-to-Agent (A2A)` (`a2a_protocol.py`)

Модуль [`src/hh_agent/application/a2a_protocol.py`](../src/hh_agent/application/a2a_protocol.py) заменяет обмен PDF-файлами прямым протоколом `a2a-hiring-handshake/2027-v1`:

```mermaid
sequenceDiagram
    participant E as "Employer Screening Agent"
    participant C as "Candidate Career OS (hh-agent)"
    participant H as "Human Owner (Escrow / Exception)"

    E->>C: "1. GET /.well-known/agent.json (Zero-PII возможности)"
    E->>C: "2. A2AVacancyInquiry (условия, вилка, challenge_nonce)"
    C-->>E: "3. A2ACapabilityPresentation (QUALIFIED_ZERO_PII + VC digests, контакты скрыты)"
    E->>C: "4. A2AEmployerCommitment (INTERVIEW_INVITE + ставка >= net floor)"
    C->>H: "Запрос одноразового мандата на раскрытие выбранного канала (email)"
    H-->>C: "ApprovalMandate (nonce погашен в SQLite)"
    C-->>E: "A2AContactReleaseReceipt (только разрешённый канал связи)"
```

На шагах 1–3 ФИО, телефон, почта, Telegram и свободный текст заметок кандидата полностью удерживаются внутри локального ядра (`contacts_withheld: true`). При нераспознанном обязательном условии возвращается `PAUSED_CANDIDATE_ACTION` вместо ложного отказа или фабрикации. Раскрытие выбранного канала связи на шаге 4 возможно только при встречном обязательстве работодателя `INTERVIEW_INVITE` не ниже чистого порога оплаты кандидата и погашении одноразового криптографического мандата согласия.

## 6. Индекс сигнала Спенса и двусторонний торг Нэша (`ZOPA`) с защитой от зондирования

- **`compute_spence_signal_index()` (`career_os.py`):** вычисляет сопротивляемость профиля дешёвой имитации $\Sigma_{\text{Spence}} \in [0, 1]$ (штраф за неподкреплённые плашки навыков, вес `0.20` для пассивных обязанностей, `0.55` для структурных CAR/STAR фактов, `0.80` для внешних источников и `1.00` для криптографических W3C VC 2.0 `eddsa-jcs-2022`).
- **`evaluate_bilateral_zopa()` + `A2ASalaryProbeGuard` (`a2a_protocol.py`):** решает проблему якорного занижения зарплаты («назовите ожидания первыми»). Максимизирует произведение взаимных излишков Нэша $(S - C_{\min}^{\text{net}})(E_{\max}^{\text{net}} - S)$ на отрезке $[\max(C_{\min}^{\text{net}}, E_{\min}^{\text{net}}), E_{\max}^{\text{net}}]$ с учётом пяти ступеней НДФЛ 13–22%, защищая кандидата нижней границей грейда компании при $E_{\min}^{\text{net}} > C_{\min}^{\text{net}}$ и блокируя попытки враждебного бота вычислить минимум зарплаты бинарным поиском (`A2A_SALARY_ORACLE_LOCKED`).
