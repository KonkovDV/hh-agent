---
title: "ADR-005 — Трёхуровневый запуск, 1-проходный Express и роутинг квот Gemini 4"
status: accepted
date: "2026-12-29"
last_updated: "2026-12-29"
---

# ADR-005: Трёхуровневый запуск, 1-проходный Express и роутинг квот Gemini 4

[← Список ADR](README.md) · [Карта документов](../README.md)

## Контекст

По мере роста функциональности `hh-agent` до 24 MCP-инструментов (28 с v1.16.0) и 80+ модулей возникли три практических барьера:

1. Высокий порог первого знакомства для пользователя без опыта терминала.
2. Повторные прогоны `MirrorHHJudge` и `ResumeSlotSelector` при последовательном вызове анализа вакансии, 8-читательского симулятора, ATS-адаптации и генерации письма.
3. Избыточный расход токенов и риск `HTTP 400` / выгорания квоты при работе с thinking-моделями Gemini 4 без ролевого разделения.

## Решение

1. **Трёхуровневая лестница запуска без потери приватности:**
   - **Уровень 1 (~5 сек, без сервера):** клиентское приложение [`site/try.html`](../../site/try.html) + [`site/try.js`](../../site/try.js) на GitHub Pages с жёсткой политикой `connect-src 'none'`, без inline `<script>` и `innerHTML` (`C-159`).
   - **Уровень 2 (~20 сек, ПК):** локальный запуск `.\start.bat -ConnectAgents` / `./start.sh --connect-agents` с веб-вкладкой **«Старт и Автопилот»** и автонастройкой Antigravity + OpenAI Codex CLI без записи секретов в конфиги (`C-152`, `C-153`).
   - **Уровень 3 (~2 мин, личный 24/7 HTTPS VPS):** стек [`deploy/docker-compose.https.yml`](../../deploy/docker-compose.https.yml) + [`deploy/Caddyfile`](../../deploy/Caddyfile) + [`deploy/deploy-vps.sh`](../../deploy/deploy-vps.sh) с авто-TLS (Let's Encrypt), HSTS, `--allowed-host` и fail-closed Bearer `/mcp` (`C-158`).
2. [Экспресс-разбор](../../src/hh_agent/application/express.py) в CLI и `POST /api/express` выбирает резюме и вызывает `MirrorHHJudge` не более одного раза. Жёсткий отказ останавливает оценку до выбора резюме. При обязательном тесте и внешней форме возможна только локальная диагностика. Для письма действуют те же [проверки](../../src/hh_agent/application/draft_review.py), что для очереди и смены фактов. Экспресс-разбор не ведёт историю, не выдаёт мандат и не меняет состояние отклика (`C-157`).
3. **Быстрый SQLite WAL:** [`SQLiteStateRepository`](../../src/hh_agent/infrastructure/storage_sqlite.py) включает `PRAGMA synchronous=NORMAL`, `temp_store=MEMORY` и `busy_timeout=5000` при сохранении `WAL`, `foreign_keys=ON` и ACID Merkle-журнала (`C-158`).
4. **Квото-экономный роутинг Gemini 4:** [`OpenAICompatibleLLMProvider`](../../src/hh_agent/infrastructure/llm_providers.py) разделяет роли (`Neon` — планирование/проверка, `Hydrogen` `low`/`medium` — массовые шаги в 2 раза дешевле, `Carbon` `medium`/`high` — глубокий анализ), защищает запросы от `HTTP 400` (`minimal -> low`, запрет `xhigh` для `carbon`, без `temperature`, `response_format=json_object`), упорядочивает статичный префикс под Implicit Prefix Caching и останавливает внешний батч после 2 подряд ошибок (`C-154`–`C-156`).

## Последствия

- Новый пользователь получает первую пользу за 5 секунд в браузере и переходит к полной локальной или 24/7 HTTPS-версии без переучивания.
- Около 80% рутинного разбора выполняется локально за `0` токенов; внешняя модель подключается только по требованию и с жёстким предохранителем бюджета.
- Подробная схема приведена в [`22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md`](../22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md) и [`23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md`](../23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md).
