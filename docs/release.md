# Сборка и проверка выпуска

[Процесс выпуска](../.github/workflows/release.yml) запускается для тега `v*`. Начиная с `v1.14.0`, [публикация GitHub Pages](../.github/workflows/pages.yml) также выполняется **из тега `v*`** (при `push` тега или `release.published`), чтобы `evidence-summary.json` (`version` и `source_revision`) всегда строго совпадал с релизным артефактом. Тег должен точно совпасть с версией в `pyproject.toml` с префиксом `v`. Выпуски до `v1.6.0` включительно собраны предыдущим процессом. Новая схема не добавляет им подпись задним числом; начиная с `v1.7.0` выпуск проходит раздельные этапы сборки, аттестации и публикации.

## Что показывает сайт

[Сборка Pages](../.github/workflows/pages.yml) берёт исходники **релизного тега `v*`** (PR в `main` запускает только проверочную сборку без деплоя). В `evidence-summary.json` поле `source_revision` содержит SHA коммита тега, при локальном запуске без `GITHUB_SHA` оно равно `null`. Поле `version` обязано совпадать с тегом (`scripts/lint_claims.py --evidence _site/evidence-summary.json --tag "$GITHUB_REF_NAME"`).

[Шаблон](../site/index.html) и [переводы](../site/copy.json) общие для `index.html` и `en.html`. Отдельно собирается полностью клиентская страница экспресс-проверки [`try.html`](../site/try.html) + [`try.js`](../site/try.js) (политика `connect-src 'none'`, без inline `<script>` и без `innerHTML`). В примерах есть кнопки выбора требования, ответа и команды запуска. Без JavaScript варианты показаны один за другим. [Сборщик](../scripts/build_site.py) рассчитывает оценки по учебным данным. В `demo/training.json` находятся исходные фразы и разборы, в `demo/offers.json` — проверка переезда, в `demo/search-lab.json` — ход расширения поиска.

`tests_count` считает определения функций `test_*` в файлах `tests/test_*.py`. Одна функция с параметрами порождает несколько случаев. Число исполненных проверок и покрытие смотрите в отчёте pytest для нужного коммита.

## Локальная проверка

Из чистого рабочего дерева с Python 3.12+ выполните единый релизный шлюз (`python scripts/agent_gate.py --tier release --json`) или пошаговые команды ниже. Для повторной сборки используйте новый пустой каталог, чтобы случайно не проверить устаревший архив.

```bash
python -m pip install -e ".[dev]" build
ruff check src tests scripts
mypy --strict src/hh_agent
pytest -v
python scripts/check_mutations.py
python scripts/lint_claims.py
python scripts/check_markdown_links.py
python scripts/build_site.py --out _site
python scripts/verify_site.py _site
python scripts/lint_claims.py _site
python -m build --outdir outputs/dist_check
python scripts/verify_dist.py outputs/dist_check
```

[Проверка мутаций](../scripts/check_mutations.py) сначала запускает [граничные тесты](../tests/test_safety_boundaries.py) без изменений. Затем во временной копии пакета по одному меняет пятьдесят две граничных проверки (включая `#48`–`#52`: фильтрацию профилей `TOOL_PROFILES` в `mcp_server.py`, `ed25519_verify` в `protocol_2027.py`, `PRAGMA secure_delete=ON` в `storage_sqlite.py`, редакцию секретов в кавычках в `scripts/log_distill.py` и `detect_prompt_injection` в `scripts/check_skill_budget.py`, а ранее сорок семь правил: знаменатель Gwet's AC1, порог шлюза `C1` по квадратично взвешенной κ и флаг неинформативной TOST-абстенции; исходные пять, четыре проверки бэкапов/рублей/зонд-защиты, шесть инвариантов post-application: `StoryBank`, `FollowupCadence`, `ReplyClassifier`, `ghost_jobs`, `SalaryGapAnalyzer`, `ContractCompanion`, проверку SHA-256 снимка ESCO-RU, нейтрализацию разделителей в `spotlight_untrusted_text`, fail-closed пин holdout SHA-256, границу календарного МРОТ-2027, запрет `self_declared` в `credentials_import.py`, включительную границу `2027-02-08` в `hh_api_access_advisory`, allowlist метаданных `build_human_oversight_log`, порог `min_cell` в `compute_sector_arbitrage`, защиту hex-ID от ложной маскировки телефона в `pii.py`, разбор одиночной рублёвой суммы, `_detect_work_format` и агентные навыки с NegEx в `TelegramVacancyParser`, разбор `application/ld+json; charset=...` и агентные навыки в `parse_hh_jobposting_html`, разбиение абзацев `_split_contract_blocks` в `offer_stage.py`, лимит фида `_MAX_FEED_VACANCIES` в `vacancy_inbox.py`, запрет одиночных суррогатов в быстром RFC 8785 JCS `jcs_merkle.py`, лимит/NUL-фильтр `ingest_career_feed_upload` в `interfaces/web/runtime.py`, редакцию ПДн в `ConsoleNotifier._format_card`, поддержку `salary.amount` в `vacancy_from_dict`, исключение `WITHDRAWN` из `submitted_count` в `FunnelDiagnosticsEngine`, три инварианта `monetization.py`: границу `ref >= expires_dt`, обязательность `ossCoreAlwaysFree=True` и HTML-экранирование в white-label досье консультанта, а также суффиксный NegEx и границу положительного списка в `nlp_guard.py`). Для каждого изменения должен упасть предусмотренный тест с ошибкой утверждения. Ошибка импорта, пропуск, таймаут или потеря места замены останавливают проверку. Это фиксированный набор дефектов. Доля в нём не характеризует все возможные мутации программы.

[Проверка архивов](../scripts/verify_dist.py) сверяет имена и состав wheel и sdist, наличие типизации и таксономии. Скрипт создаёт `SHA256SUMS.txt` или сравнивает с существующим файлом. Для проверки скачанных файлов положите оба архива и исходный манифест в один каталог и запустите скрипт из исходников соответствующего тега с параметром `--tag`. Совпадение хешей удостоверяет соответствие манифесту. Происхождение проверяется отдельно.

## Права и публикация

1. `build` имеет только `contents: read`. Задача проверяет код, собирает файлы и передаёт идентификатор загруженного артефакта.
2. `attest` скачивает артефакт по этому идентификатору, проверяет контрольные суммы и создаёт подписанное свидетельство происхождения в формате SLSA Provenance v1 для обоих архивов и манифеста. Только у этой задачи есть `id-token: write` и `attestations: write`.
3. `publish` ждёт успешной аттестации, скачивает те же файлы, проверяет контрольные суммы и создаёт GitHub Release. Только эта задача имеет `contents: write`. В ней нет установки пакета и запуска кода из репозитория.

Для нового выпуска мейнтейнеру нужны доверенный ключ подписи и разрешение на создание тега. Параметр `gh release create --verify-tag` проверяет наличие тега, но сам по себе не проверяет криптографическую подпись.

### Чек-лист настроек репозитория (выполняет владелец)

Эти пункты требуют прав администратора GitHub и **не изменяются автоматически** из workflow (актуальный статус сверен `2027-01-01`):

- [x] **Immutable Releases (включено 2026-12-31, `enabled=true`):** в `Settings → General → Releases` включены неизменяемые релизы (защита опубликованных `.whl`/`.tar.gz`/`SHA256SUMS.txt` от перезаписи):
  ```bash
  gh api -X PUT repos/KonkovDV/hh-agent/immutable-releases
  ```
- [x] **Tag Protection Ruleset (`protect-release-tags`, id `30977553`, активно с 2026-12-31):** правило для `refs/tags/v*` с запретом удаления и перезаписи (force-push):
  ```bash
  gh api -X POST repos/KonkovDV/hh-agent/rulesets --input - <<'JSON'
  {
    "name": "protect-release-tags",
    "target": "tag",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]
  }
  JSON
  ```
- [x] **Branch Protection Ruleset (`protect-main`, id `30977554`, активно с 2026-12-31) + автоматизация репозитория:** для `main` включены запрет удаления и force-push, обязательный PR и 4 проверки CI (`lint-and-typecheck`, `test (3.12)`, `test (3.13)`, `cli-and-site-smoke`); включены `allow_auto_merge=true`, `delete_branch_on_merge=true`, Dependabot vulnerability alerts и automated security fixes.
- [x] **Подпись тегов SSH (подтверждено `2027-01-02`, ключ `id: 1474247`, первый подписанный релиз `v1.21.1`):** сверьте аккаунт и публичный ключ из `user.signingkey`. Если ключ отсутствует в разделе GitHub Signing Keys, зарегистрируйте именно этот публичный ключ. Для этого нужна [возможность добавления ключей подписи](https://docs.github.com/en/rest/users/ssh-signing-keys#create-a-ssh-signing-key-for-the-authenticated-user). Проверьте автора тега и подтверждённую почту. Перед созданием тега дождитесь зелёного CI на итоговом коммите и успешного релизного шлюза. Запускайте команды по отдельности и остановитесь при любой ошибке.

  ```bash
  git config --get user.signingkey
  # Только для ещё не зарегистрированного ключа
  gh ssh-key add "$(git config --path user.signingkey)" --type signing
  python scripts/agent_gate.py --tier release --json
  git tag -s v1.21.1 -m "hh-agent v1.21.1"
  git verify-tag v1.21.1
  ```
- [x] **Жёсткая проверка подписи в `release.yml` (fail-closed, включено `2027-01-01`):** переменная репозитория активна; до загрузки Signing Key в GitHub неподписанный тег в `origin` не отправляется:
  ```bash
  gh variable set REQUIRE_SIGNED_TAGS --body true
  ```

## Проверка скачанного выпуска

Для будущего выпуска, созданного этим процессом, подставьте тег вместо `TAG` и имя файла вместо `FILE`. Повторите первую команду для каждого из трёх файлов. Две следующие команды предназначены для неизменяемого релиза.

```bash
gh attestation verify FILE --repo KonkovDV/hh-agent --signer-workflow KonkovDV/hh-agent/.github/workflows/release.yml --source-ref refs/tags/TAG
gh release verify TAG --repo KonkovDV/hh-agent
gh release verify-asset TAG FILE --repo KonkovDV/hh-agent
```

Свидетельство связывает файл с процессом сборки и исходной ссылкой. Отдельно проверяйте исходный коммит и то, кто вправе изменять процесс. Конкретный уровень SLSA проект не заявляет. Описание механизмов GitHub приведено в [источниках 22–24](sources.csv).
