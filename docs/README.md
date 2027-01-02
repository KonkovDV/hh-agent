# Документация hh-agent

[Начать работу](../README.md) · [English](../README.en.md) · [Словарь](GLOSSARY.md) · [История изменений](../CHANGELOG.md)

## Для кандидата

- [Проверка в браузере и из архива](../README.md) — 5-секундный клиентский разбор (`try.html`), сравнение условий и запуск без установки пакета.
- [Четыре жизненных режима Personal Career OS](25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md) — работа радара рынка во время трудоустройства (`passive_radar`, `selective_upgrade`), активный поиск (`active_precision`) и бережный режим (`calm_recovery`).
- [Запуск, Express, Docker и 24/7 HTTPS VPS](operations.md) — локальный запуск «из коробки», 1-проходный `express`, учебная база, Docker, личный HTTPS-сервер (`deploy/deploy-vps.sh`), команды Telegram, выбор контактов и устранение неполадок.
- [Подготовка к собеседованию](interview.md) — роли, повторная попытка, календарь, сравнение условий и воронки.
- [Ограничения](../LIMITS.md) — откуда берутся сведения об опыте, что видят внешние сервисы и как интерпретировать оценку.
- [Расширение поиска и проверка ранжирования](evaluation.md), [пре-регистрация holdout (`v1.16.0`)](preregistration.md), [datasheet holdout](../datasheets/holdout.md) и [карточка модели судьи](../model_cards/judge.md) — проверка ранжирования, селективный каскад, TOST/мощность и воспроизводимые команды.
- [Вопросы и поддержка](../SUPPORT.md).

## Для разработчика

- [План работ на 12 недель](roadmap.md), [стратегия SOTA 2026–2028 (7 ролей и горизонты v1.8–v2.0)](20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md), [OSINT публикаций hh.ru и Habr 2025–2026 (v1.10)](21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md), [оркестрация Gemini 4 и экономия квоты (v1.11)](22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md), [упрощение, 3-уровневый запуск и Express-ускорение (v1.12)](23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md), [Master Fact Ledger, слияние резюме, CAR/STAR-коуч и ATS round-trip (v1.13)](24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md), [Personal Career OS, облачные агенты (Claude Duet, Dots, Muse, Grok Bot) и протокол A2A (2027–2028)](25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md) и [контрольные примеры отбора и тренировки](quality-cases.md).
- [Устройство приложения](../ARCHITECTURE.md) и [архитектурные решения (ADR-001–ADR-005)](adr/README.md).
- [Подключение MCP](12_MCP_AGENT_INTEGRATION.md), [декларативные Zero-Secret манифесты плагинов](../deploy/plugin-manifests/antigravity-plugin.json) ([Codex](../deploy/plugin-manifests/codex-mcp-manifest.json)) и [примеры конфигураций](../examples/mcp/).
- [Post-Application Completeness (`v1.16.0`)](26_POST_APPLICATION_COMPLETENESS.md), [готовность к 2027 году и контроль (`v1.17–1.18`)](27_2027_REGULATORY_AND_MARKET_READINESS.md) и [формальная модель угроз Dolev-Yao](threat_model.md).
- [Реестр проверок](../CLAIMS_REGISTRY.md), [безопасность](../SECURITY.md) и [порядок внесения изменений](../CONTRIBUTING.md).
- [Открытые решения и Product Radar: SOTA-идеи 2027](30_OPEN_SOURCE_AND_PRODUCT_RADAR_SOTA_2027.md) — обзор `Resume-Matcher`, AIHawk, `hh-bot`, `jobsmith`, JobFunnel и HRtech-продуктов Product Radar; принятые идеи (MCP session TTL, branch-coverage gate, read-only границы).
- [Синтез SOTA-практик по репозиториям KonkovDV (2027)](31_CROSS_REPO_SOTA_SYNTHESIS_2027.md)
- [Взгляд на архитектуру и смысл с семи ролей (2027)](32_PRODUCT_ARCHITECTURE_REVIEW_2027.md)
- [Сборка и проверка релиза](release.md) и проверка чувствительности тестов к ошибкам.
- [Оценка рынка и план пилота](market.md), [OSINT Product Radar и Open-Core монетизация 2027 (`v1.21.0`)](28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md) и [справочник по экономии токенов, квоты и логов](29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md) с [перечнем источников](sources.csv).

## История разработки

Эти материалы описывают гипотезы и решения на момент конкретной версии. Для настройки текущей версии используйте [руководство по запуску](operations.md). Реконструкции поиска и отбора описывают допущения симулятора.

| Тема | Записи |
|---|---|
| Ранние исследования | [Поиск](01_RESEARCH_AND_HH_ENGINE.md), [схемы данных](02_ARCHITECTURE_AND_SCHEMAS.md), [алгоритмы](03_ALGORITHMS_AND_LOGIC.md), [планы](04_MVP_ROADMAP_2027_2028.md) |
| Оценка вакансий | [Риски](05_AUDIT_REDTEAM_MURDER_BOARD.md), [анализ работодателей](06_OSINT_SOTA_2027_MASTERPLAN.md), [стратегии отбора](07_PRECISION_FIRST_STRATEGY_2026_2028.md) |
| Инженерные решения | [Интеграции](08_KONKOVDV_SOTA_INTEGRATION.md), [границы модулей](09_DEEP_SEAMS_AND_FORMAL_ARCHITECTURE.md), [подготовка к интервью](10_KSOBESU_AND_PRODUCT_RADAR_SOTA.md), [симулятор](11_HH_ENGINE_FIRST_PRINCIPLES_AND_DIGITAL_TWIN.md) |
| Развитие интерфейсов | [Первый веб-интерфейс](13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md), [Docker](14_CAREER_OS_ESSENCE_AND_DOCKER_OPERATIONS.md), [граф навыков](15_FSP_TALENT_GITHUB_AND_PRODUCT_RADAR_SOTA.md) |
| Проверки версий | [1.3](16_EXTERNAL_SECURITY_AUDIT_HARDENING_V130.md), [1.4](17_LIVE_HH_RU_DEPLOYMENT_AND_OLLAMA_V140.md), [1.5](18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md), [1.7 и план 2026–2028](20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md), [1.10 OSINT hh.ru/Habr 2025–2026](21_HH_OSINT_2025_2026_PUBLICATIONS_AND_SOTA.md), [1.11 Gemini 4 Agents](22_GEMINI4_MULTI_ROLE_ORCHESTRATION_AND_TOKEN_OPTIMIZATION.md), [1.12 Express и 3-уровневый запуск](23_SIMPLIFICATION_LAUNCH_ARCHITECTURE_AND_OPTIMIZATION.md), [1.13 SOTA 2026 Fact Ledger и ATS Round-Trip](24_SOTA_2026_FACT_LEDGER_MERGE_STAR_AND_ATS_ROUNDTRIP.md), [Personal Career OS, облачные агенты и A2A 2027](25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md), [1.16 Post-Application Completeness](26_POST_APPLICATION_COMPLETENESS.md), [1.17–1.18 Готовность к 2027 году](27_2027_REGULATORY_AND_MARKET_READINESS.md), [1.21 OSINT Product Radar и монетизация](28_COMPETITOR_OSINT_PRODUCT_RADAR_AND_MONETIZATION_2027.md), [29 Экономия токенов и квоты](29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md) |
