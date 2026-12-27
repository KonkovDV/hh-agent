---
title: "19. Двухагентная работа Antigravity + ChatGPT Codex CLI и SOTA-бенчмарки (v1.6.0)"
doc_id: "19"
status: active
version: "1.6.0"
last_updated: "2026-12-27"
---

[← Карта документов](README.md) · [README](../README.md) · [ARCHITECTURE](../ARCHITECTURE.md) · [GLOSSARY](GLOSSARY.md) · [← 18](18_AUDIT_FIXES_AND_STRICT_TYPING_V150.md)

# 19. Двухагентная работа Antigravity + ChatGPT Codex CLI и SOTA-бенчмарки (`v1.6.0`)

Релиз закрепляет практический, проверенный вживую двухагентный контур **Antigravity + ChatGPT Codex CLI** поверх единого read-only MCP-сервера `hh-agent` (`http://127.0.0.1:8787/mcp`), а также добавляет мультидоменный синтетический корпус, property-based инварианты, mock-HTTP тесты, контрактную проверку всех `24` MCP-инструментов и supply-chain workflow релизов.

## 1. Архитектура двухагентного контура (Antigravity ↔ Codex CLI)

```mermaid
flowchart LR
    U["Пользователь (HITL)"] --> AG["Antigravity (оркестрация, UI/браузер, разработка)"]
    U --> CX["ChatGPT Codex CLI gpt-6-luna MAX (независимый аудит и прогон)"]
    AG --> BR1["hh-agent mcp-bridge (runtime .env token)"]
    CX --> BR2["hh-agent mcp-bridge (runtime .env token)"]
    BR1 --> MCP["Live Docker hh-agent-web :8787/mcp (24 read-only tools, 6 Zero-PII resources)"]
    BR2 --> MCP
    MCP --> DB["SQLite WAL v2 (ACID FSM + Merkle log)"]
```

| Роль | Инструмент | Зона ответственности |
|---|---|---|
| **Оркестратор / Разработчик** | Antigravity (`hh-agent` plugin, `hh-agent-live` skill) | Реализация фич в ветке, визуальный/браузерный инспектор, пересборка Docker, контроль `git diff` и CI/Pages |
| **Независимый аудитор / Ревьюер** | ChatGPT Codex CLI (`gpt-6-luna`, `reasoning = "max"`) | Read-only прогон CLI/MCP «от и до», независимое подтверждение багов, проверка инвариантов, фиксация расхождений |
| **Общий контракт безопасности** | `hh-agent mcp-bridge` + `ADR-004` | Оба агента получают строго read-only инструменты (`readOnlyHint=true`, `destructiveHint=false`) и Zero-PII ресурсы; Bearer-токен читается из `.env` в рантайме и не хранится в JSON/TOML |

## 2. Подключение ChatGPT Codex CLI к живому `hh-agent`

Генерация готовой TOML-секции без секретов:

```powershell
hh-agent mcp-config --client codex-live --port 8787 --env-file C:\HH\.env
```

Пример конфигурации — [`examples/mcp/codex_live_mcp.toml`](../examples/mcp/codex_live_mcp.toml). Регистрация одной командой:

```powershell
codex mcp add hh-agent -- hh-agent mcp-bridge --url http://127.0.0.1:8787/mcp --env-file C:\HH\.env
```

### Практические уроки эксплуатации Codex CLI на Windows

1. **Песочница без UAC (`1223`):** если `codex doctor` сообщает `elevated Windows sandbox provisioning is incomplete`, неинтерактивный `codex exec` запускается с `-c 'windows.sandbox="unelevated"'`.
2. **Ограничения `WinError 5` в `unelevated`:** операции `pytest tmp_path` и рекурсивное удаление `_site` внутри `unelevated`-песочницы могут завершаться `WinError 5` — это честно помечается как `BLOCKED` и перепроверяется на хосте или в CI.
3. **Кодировка UTF-8 в PowerShell 5.1:** передавайте кириллические промпты в `codex exec -` бинарным потоком (например через Python `subprocess.run(..., stdin=open(..., "rb"))`), чтобы избежать потерь в `$OutputEncoding`.
4. **Защита от шума ресурсов:** вызывайте `read_mcp_resource` с точными URI `hh-agent://...` вместо нефильтрованного `list_mcp_resources`, чтобы не затягивать посторонние плагины.
5. **Чистая гигиена секретов:** ни Antigravity, ни Codex CLI не читают и не печатают `.env`, `HH_AGENT_MCP_TOKEN`, `config/config.local.toml` или содержимое `data/private/`.

## 3. Усиления качества `v1.6.0` (Stage 2)

- **Единые дефолты CLI (`S-06`):** `DEFAULT_POLICY_PATH = "config/config.example.toml"`, `DEFAULT_DB_PATH = "outputs/hh_agent.db"` (и `DEFAULT_DEMO_DB_PATH = "outputs/demo.db"` для фикстурного `demo`).
- **Полная проверка границ слоёв (`tests/test_compliance_ast.py`):** направление `domain ← safety ← application ← infrastructure ← interfaces` проверяется автоматически AST-тестом (два существующих lazy-fallback импорта `LocalHeuristicLLMProvider` явно задокументированы).
- **Property-based инварианты без новых зависимостей (`tests/test_properties_and_contracts_v160.py`):** детерминированный `random.Random` проверяет JCS/Merkle round-trip и tamper detection, `OnlineQuotaAllocator` Prefix Guard, монотонность PAVA (`IsotonicCalibrator`), покрытие `SplitConformalClassifier`, монотонность НДФЛ 2025 и точность `pulls == 1` в `ThompsonSamplingRouter`.
- **Оффлайн mock-HTTP тесты (`Q-07`):** локальный mock `/v1/chat/completions` проверяет `PIIRedactor.redact → HTTP → llm_cache → restore`, retry на `500` и блокировку `ru_cloud_only`; mock `urlopen` проверяет `OfficialHHApiClient` (`403`/CAPTCHA, `429 Retry-After`, гидратацию и HTML-очистку).
- **Мультидоменный синтетический корпус:** [`data/fixtures/sandbox_multidomain.json`](../data/fixtures/sandbox_multidomain.json) — `30` полностью синтетических вакансий в `6` доменах (`backend`, `robotics_embedded`, `data_ml`, `devops_sre`, `qa`, `bioinformatics`), включая `gross/net`, `NegEx`, омоглифы, `prompt injection`, `has_test`, внешний `response_url` и архивированные позиции.
- **Контракт-тест MCP (`24` инструмента):** проверяет `annotations.readOnlyHint == True`, `destructiveHint == False`, `inputSchema` (наличие `items` у всех `array`), Zero-PII во всех `6` ресурсах + шаблоне и наличие `4` промптов.
- **CI Coverage Gate & Supply-Chain Release:** в [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) включён `--cov-fail-under=82` (Python 3.12), добавлен [`.github/workflows/release.yml`](../.github/workflows/release.yml) на теги `v*` (с проверкой `py.typed`/`tech_taxonomy.json` в колесе, `SHA256SUMS.txt` и `gh release create`, без сторонних непиненных actions).
- **Словарь простыми словами:** [`docs/GLOSSARY.md`](GLOSSARY.md).

## 4. Честный результат мультидоменного стресс-бенчмарка (`K=5`, `30` синтетических вакансий)

| Конфигурация | `nDCG@K` | `Q@K` | `P@K` | `R@K` | `LLM` | `Экономия` |
|---|---:|---:|---:|---:|---:|---:|
| `baseline_tier1_only` | `0.861` | `0.700` | `1.000` | `0.417` | `0` | `100.0%` |
| `tuned_cascade_judge` | `0.584` | `0.600` | `0.800` | `0.333` | `20` | `33.3%` |

Дельта `tuned - baseline`: `dnDCG=-0.277`, `dQ=-0.100`, `p=0.0050`, `95% Bootstrap CI = (-0.1621, -0.0317)`, **`promotion_approved=False`**. Это намеренно честный результат: на однодоменном `sandbox_dataset.json` каскад выигрывает (`0.845 → 1.000`), а на сложном 6-доменном корпусе с ловушками `SandboxEvaluator` (CIKM 2007) корректно **блокирует автоматическое продвижение** эвристического судьи, показывая точку роста для калибровки кросс-доменных весов на реальной выборке.

## 5. Границы честности

- Корпус `sandbox_multidomain.json` полностью синтетический; оценки на нём нельзя трактовать как статистику живых откликов на `hh.ru`.
- Для продвижения порогов в боевой режим по-прежнему требуется `>= 100` размеченных живых исходов (`LIMITS.md`).
