# 32. Взгляд на архитектуру и смысл `hh-agent` с семи ролей (2027)

[Карта документов](README.md) · [Архитектура](../ARCHITECTURE.md) · [Ограничения](../LIMITS.md) · [Безопасность](../SECURITY.md) · [Синтез SOTA](31_CROSS_REPO_SOTA_SYNTHESIS_2027.md)

## 1. Суть и смысл

`hh-agent` — локальная Personal Career OS для рынка `hh.ru`: она превращает сырую вакансию в
**доказательное решение** (что подтверждено фактами, чего не хватает, сколько это на руки,
какой риск), готовит черновик письма/резюме без выдуманных утверждений и оставляет финальное
действие человеку. Ключевой принцип: **модель предлагает, код проверяет, человек решает**.

Проект полезен четырём аудиториям:

- **Кандидат** — быстрый отбор, объяснимые пробелы, зарплата net/gross, письмо по своим фактам.
- **Человек в сложном поиске** — полностью локальный режим без ключей и API, «спокойный темп».
- **HR/работодатель** — меньше спама и шаблонных ИИ-писем, уважение к cooldown холдинга.
- **Консультант и ИИ-агенты** — read-only MCP, A2A-рукопожатие Zero-PII, мандатные конверты.

## 2. Академический взгляд

- Доказательный вердикт: `MirrorHHJudge` выдаёт только вердикты с дословной цитатой, а итоговый
  score, cutoff и bucket считает детерминированный код (`compute_deterministic_score`).
- Методология: pre-registered holdout с SHA-256, TOST/power, bootstrap CI, sign-flip permutation,
  Gwet AC1/Cohen κ/QWK, split conformal, isotonic PAVA, Thompson sampling с цензурированием
  отложенного отклика, FSRS-6, anytime-valid e-process (новый модуль `sequential_eval.py`).
- Честность ограничений: `LIMITS.md` фиксирует доменное смещение судьи, малые выборки,
  не-constant-time Ed25519 и отсутствие юридической сертификации. Утверждения реестра
  привязаны к тестам и проверяются `lint_claims.py` (включая существование ссылок на тесты).

## 3. Программистский и технический взгляд

- Гексагональные границы закреплены AST-тестами: `domain` чист, `safety` изолирован,
  `notary.py` не импортирует `application.*`.
- 16-состоятельный FSM с BFS-проверкой достижимости, терминальности и запрета обходов.
- Двухфазный HITL: `approve` не равен `confirm-sent`; HMAC-мандат привязан к письму,
  ревизии, вакансии, резюме и nonce; nonce не сжигается при неверной подписи.
- ACID-переходы `commit_transition_atomic`: applications, state_events, seen, cooldown,
  outbox, manual_queue. Outbox имеет идемпотентный ключ `submit:<vacancy_id>`.
- Интерфейсы декомпозированы: `interfaces/web/handler.py` (HTTP), `interfaces/web/runtime.py`
  (состояние), `interfaces/mcp_tool_schemas.py` (каталог MCP), `interfaces/mcp_http.py`
  (`SessionStore` с TTL/LRU и проверками Host/Origin/Bearer).
- Ноль runtime-зависимостей (`dependencies = []`), Python 3.12+, strict mypy, ruff.

## 4. Взгляд ИБ

- **Fail-closed:** 403/CAPTCHA/`has_test`/внешняя форма → `PAUSED_HUMAN_ACTION`, без обходов.
- **Zero-PII / 152-ФЗ:** `PIIRedactor` до внешних LLM и Merkle-журнала, crypto-shredding,
  `ru_cloud_only`, локальный режим без сети.
- **Веб/MCP:** CSP без `innerHTML`, Host 421, Origin 403, CSRF для POST `/api/*`,
  Bearer на не-loopback, лимит тела, TTL/лимит сессий, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cache-Control: no-store` для MCP.
- **Криптография:** RFC 8032 Ed25519 (векторы + кросс-проверка), RFC 8785 JCS, Merkle RFC 6962/9162;
  ограничения по side-channel явно указаны в `LIMITS.md`.
- **Остаточные риски:** локальный доступ к БД/ключу вне модели угроз; нужен внешний корень Merkle.

## 5. Серверный и эксплуатационный взгляд

- SQLite WAL, `synchronous=NORMAL`, `busy_timeout`, `foreign_keys`, `secure_delete`,
  миграция `user_version=3` с индексами и безопасным порядком DDL/ALTER.
- `vacuum`-совместимый purge, бэкапы с проверкой WAL/Zip-Slip, ежедневные слоты UTC,
  `restore_drill.py`, `check_runtime.py --require-backup`.
- Docker Compose и Caddy HTTPS-стек, rate-limit 60/мин `/mcp`, 120/мин `/api`, HSTS,
  авто-TLS; локальный запуск `start.bat`/`start.sh` и уровень 1 `site/try.html`.
- Автоматизация: `scripts/check_all.py` — единый end-to-end прогон; `agent_gate.py` —
  быстрый/PR/релизный шлюз; `mutation_score.py` параллельно считает auto-mutation score.

## 6. HR-взгляд

- `AntiSlopLinter` отсекает штампы, копипасту JD, неукоренённые скиллы и шаблоны.
- Каждое утверждение письма привязано к `EvidenceFact` выбранного слотового резюме;
  `ClaimVerifier` и нотариус ловят полярность/числа/оговорки.
- Вежливость к работодателю: дневные/часовые лимиты, cooldown по компании и холдингу,
  запрет массового спама, HITL по умолчанию, ручной `confirm-sent`.
- Прозрачность: `funnel`, `diagnose-funnel`, `kanban`, `readiness`, вежливые подсказки
  по дефициту выборки и перегрузке интервью.

## 7. Взгляд специалиста по HH

- Учтены реалии 2027: МРОТ 28 935 ₽ (2026 — 27 093 ₽), прогрессивный НДФЛ 13–22%,
  правило `has_test`/внешней формы, пивот API с 2027-02-08 и оффлайн-каналы `VacancyInbox`.
- Оценка вакансии разделяет обязательные/желательные требования, cutoff, грейд, формат,
  зарплату gross/net, свежесть, репост/ghost-сигналы.
- A2A-рукопожатие Zero-PII, `PolicyEnvelopeMandate`, W3C VC 2.0 `eddsa-jcs-2022`,
  зарплатный торг ЗОПА и эскроу контактов.
- Ограничения: калибровка под IT и малые синтетические выборки; выводы на других доменах
  требуют отдельной проверки.

## 8. Итог

Сильные стороны — доказательность, HITL и криптографическая привязка одобрений, изоляция
нотариуса, read-only MCP, честные ограничения и воспроизводимые артефакты. В 2027-01-02
добавлены: интеграция AUD-01..AUD-14 и P1/P2-исправлений, TTL/лимит MCP-сессий, декомпозиция
интерфейсов, auto-mutation score, evidence-weighted coverage, e-process, audit sampling,
проверка ссылок реестра утверждений, полная автоматизация `check_all.py` и дополнительные
security-заголовки. Следующий фокус — расширение калибровочных данных на несколько доменов,
внешний корень Merkle для независимого аудита и дальнейшее покрытие интерфейсных ветвей.
