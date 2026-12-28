---
title: "23. Архитектура простого запуска, 1-проходный Express и оптимизация скорости (v1.12.0)"
doc_id: "23"
status: active
version: "1.12.0"
last_updated: "2026-12-29"
---

[← Gemini 4 Agents](22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md) · [Карта документов](README.md) · [Запуск и настройка](operations.md) · [Реестр проверок](../CLAIMS_REGISTRY.md)

# 23. Архитектура предельного упрощения, запуска и ускорения `hh-agent`

## 1. Суть и смысл задачи: убрать трение между человеком и результатом

У соискателя нет задачи «администрировать 8 вкладок, JSON-файлы и 24 инструмента». У него есть ровно **3 осмысленных этапа**:

```mermaid
flowchart LR
    S1["1. Профиль\n(1 файл .docx/.txt)"] --> S2["2. Разбор вакансии за 1 проход\n(Скор + 3 папки ИИ hh + Флаги + Письмо)"]
    S2 --> S3["3. Действие\n(Одобрить + Скачать DOCX + Откликнуться)"]
    S3 --> S4["4. Обучение цикла\n(Статусы, интервью, кэш, автопилот)"]
```

Смысл каждой технической подсистемы `hh-agent` сводится к одному измеримому эффекту:
- **Отсечь шум до траты времени и токенов** (`Tier 0` + `Tier 1` + `VacancyRedFlagDetector` + `detect_ai_inflated_vacancy`).
- **Показать невидимую сторону hh.ru заранее** (`HH8ReaderDigitalTwin` + 3 папки `EmployerAIAssistantAudit` + суточная свежесть + `unbacked_skill_tags`).
- **Исключить выдумывание и ИИ-штампы** (`MirrorHHJudge` с дословными цитатами + `ClaimVerifier` + `AntiSlopLinter` + `ZeroFabricationResumeAdapter`).
- **Свести рутину к минимуму без потери контроля** (`analyze_vacancy_express` в 1 проход, двухшаговый HITL с `MandateAuthority`, фоновый `AutopilotController` по официальному OAuth 2.0 `api.hh.ru`).

---

## 2. Трёхуровневая архитектура запуска (от 5 секунд до 24/7 HTTPS)

| Уровень | Как запускается | Время старта | Где хранятся данные | Что доступно |
|---|---|---|---|---|
| **Уровень 1 · Сайт в браузере (Zero-Install)** | Открыть [`try.html`](https://konkovdv.github.io/hh-agent/try.html) на GitHub Pages (`site/try.html` + `site/try.js`). | **5 секунд** (без установки) | Только в оперативной памяти вкладки (строгий CSP `connect-src 'none'`). | Мгновенный разбор совпадения, граф смежных навыков, прогноз папки ИИ hh, НДФЛ 13–22%, красные флаги, Anti-Slop письма. |
| **Уровень 2 · Локальный запуск в 1 клик** | Windows: `.\start.bat -ConnectAgents`<br>macOS/Linux: `./start.sh --connect-agents`<br>Docker: `.\start-docker.ps1` | **20–30 секунд** | Локально (`outputs/hh_agent.db`, `data/private/`). | Всё ядро: вкладка «Старт и Автопилот», загрузка `.docx` файлом, 1-проходный `POST /api/express`, экспорт `.docx`/ZIP-пакета, официальный OAuth 2.0 `hh.ru`, фоновый автопилот, автоподключение **Antigravity** и **Codex** (`/mcp`). |
| **Уровень 3 · Личный 24/7 HTTPS-сайт на VPS** | `DOMAIN=hh.example.ru ./deploy/deploy-vps.sh` (`deploy/docker-compose.https.yml` + `deploy/Caddyfile`). | **2 минуты** (один раз) | Личный VPS (рекомендуется в РФ под 152-ФЗ), авто-TLS Let's Encrypt + HSTS + Bearer-токен. | Доступ 24/7 с телефона и ноутбука, фоновый автопилот, Telegram-бот, удалённый HTTPS MCP для Antigravity и Codex (`hh-agent connect-agents --url https://hh.example.ru/mcp`). |

---

## 3. Архитектурные оптимизации скорости, токенов и квоты

| Узкое место раньше | Оптимизация в `v1.11.0`–`v1.12.0` | Измеримый эффект |
|---|---|---|
| Повторные вызовы `MirrorHHJudge`, `ResumeSlotSelector` и `Tier1HybridScorer` при анализе одной вакансии + 5–6 шагов агента | Единый 1-проходный **`analyze_vacancy_express()`** ([`express.py`](../src/hh_agent/application/express.py), CLI `hh-agent express`, Web `POST /api/express`) переиспользует один `judge_report` для Digital Twin и генератора писем. | 1 вызов вместо 5–6; локальный оффлайн-проход выполняется за миллисекунды; в 5× меньше обращений агентов. |
| Одна тяжёлая LLM на все критерии + риск `HTTP 400` на Gemini 4 | Ролевой роутер **Gemini 4 (`Neon`/`Hydrogen`/`Carbon`)** в [`llm_providers.py`](../src/hh_agent/infrastructure/llm_providers.py): массовые критерии на `gemini-4-hydrogen` + `low` (в 2× дешевле Neon), без `temperature`, защита от `minimal`/`xhigh` для `carbon`. | До 50–80% экономии бюджета и reasoning-токенов. |
| Переменный критерий стоял до статичных фактов профиля | Порядок промпта перевёрнут под **Implicit Prefix Caching (`>= 4 096` токенов, `\$0.15/1M`)** поверх локального SHA-256 `llm_cache`. | До 95% экономии на входных токенах при пачке из 10–25 вакансий. |
| Ретраи при исчерпанной квоте / 401 | Стоп после 2 подряд ошибок (`max_consecutive_failures=2`) + немедленный отказ от ретраев `400/401/403` с переходом на `LocalHeuristicLLMProvider`. | Нулевое сжигание квоты на сбойных батчах. |
| Конкурентный доступ Web + MCP + Autopilot к SQLite | В [`storage_sqlite.py`](../src/hh_agent/infrastructure/storage_sqlite.py) включены `WAL`, `synchronous=NORMAL`, `temp_store=MEMORY`, `busy_timeout=5000`. | Быстрые коммиты и отсутствие блокировок при параллельной работе панели, автопилота и агентов. |
