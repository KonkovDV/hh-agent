# Пре-регистрация независимой holdout-проверки селективного каскада (`v1.16.0`)

[Измерение качества](evaluation.md) · [План работ](roadmap.md) · [Реестр утверждений](../CLAIMS_REGISTRY.md)

**Дата фиксации:** 2026-12-31.  
**Статус:** зафиксировано и закоммичено **до** создания и просмотра независимого набора `data/fixtures/holdout_multidomain.json`.

## Причина эксперимента

Разведочный анализ в [evaluation.md](evaluation.md) на двух учебных наборах (`sandbox_dataset.json`, `n=20`; `sandbox_multidomain.json`, `n=30`) показал:

- на смешанном наборе ни один порог `min_criteria_for_reorder` не превзошёл базовый порядок после фильтров (`filtered_tier1`: `tie_averaged_ndcg = 0.8613`);
- преимущество `1.0000` над `0.9891` на IT-наборе исчезает при усреднении равных баллов (`0.9497 < 0.9891`).

Подбирать порог и подтверждать его качество на одних и тех же данных нельзя. Поэтому правило селективного каскада и все его параметры фиксируются заранее ниже и проверяются **однократно** на новом независимом синтетическом наборе.

## Гипотезы

- **H1 (безопасность / не-ухудшение на holdout):** на независимом мультидоменном наборе `holdout_multidomain.json` селективный каскад (`selective_cascade`) не уступает `filtered_tier1` по `tie_averaged_ndcg` (`selective >= filtered_tier1`) и превосходит пересортировку без защиты (`selective > tuned_cascade_judge`).
- **H2 (сохранение качества на наборах разработки):** `selective_cascade` не уступает `filtered_tier1` на `sandbox_dataset.json` и `sandbox_multidomain.json`.
- **H3 (честная публикация отрицательного результата):** прогон `hh-agent eval-sandbox --holdout --k 5` выполняется один раз. Если `selective_cascade` проиграет `filtered_tier1` или окажется в ничьей с `tuned_cascade_judge`, в `docs/evaluation.md` публикуется точный отрицательный либо нейтральный результат **без** переподбора порогов и **без** редактирования holdout-разметки.

## Зафиксированные метрики

- **Главная метрика:** `tie_averaged_ndcg` при `k = 5` (усреднение равных баллов с учётом группы за границей пятой позиции, McSherry и Najork, 2008).
- **Вторичные метрики:** сырой `ndcg_at_k`, `precision_at_k`, `recall_at_k`, `llm_calls`, `abstained_count`, `abstention_ratio`, `batch_mixed_domain`.

## Зафиксированные параметры правила

Все значения выбраны исключительно по анализу двух наборов разработки до создания `holdout_multidomain.json`:

| Параметр | Значение | Смысл |
|---|---:|---|
| `t_dom` | `0.25` | Минимальная доля токенов домена из `tech_taxonomy.json` в `title + description` |
| `min_criteria` | `5` | Минимальное число распознанных критериев судьи для пересортировки |
| `tier1_blend_weight` | `0.5` | Вес `Tier1` при разрешённой пересортировке (`0.5 * Tier1 + 0.5 * Judge`) |
| `dominant_share_threshold` | `0.50` | Если активны `>= 3` доменов и ни один не занимает `>= 50%` кандидатов, пакет считается смешанным (`batch_mixed_domain = true`) |
| `min_active_domains_for_mixed` | `3` | Минимум различных доменов для пакетного флага смешанного домена |
| `min_salary_rub` | `160000` | Общий фильтр зарплаты `Tier0` |
| `min_tier1_score` | `0.35` | Общий фильтр сходства `Tier1` |
| `k` | `5` | Глубина выдачи |

Правило:

```text
reorder_allowed = (domain_confidence >= t_dom)
                  AND (recognized_criteria >= min_criteria)
                  AND (NOT mixed_domain_flag)
                  AND (NOT batch_mixed_domain)
```

Если `reorder_allowed == False`, вакансия сохраняет оценку `Tier1` (с фильтрами каскада), а судья не меняет её порядок. В самом решении нет вызова LLM.

## План независимого holdout-набора

- Файл: `data/fixtures/holdout_multidomain.json`.
- Размер: `n = 48` синтетических вакансий (`6` на домен в `8` доменах).
- Состав доменов: `4` новых домена вне `sandbox_multidomain.json` (`product_erp`, `sales_bizdev`, `finance_accounting`, `hr_legal`) и `4` домена со свежими формулировками (`backend`, `bioinformatics`, `devops_sre`, `data_ml`).
- Профиль: `data/fixtures/candidate_profile.example.json`; время: `2026-12-26T18:00:00+03:00`.
- Ограничения данных: только вымышленные компании и идентификаторы `ho_*`, нулевое пересечение с `sb_*` и `md_*`, ноль реальных брендов и ПДн.
- Запрещено изменять параметры или метки holdout после запуска `--holdout`.

## Протокол однократного прогона

- **Коммит пре-регистрации (до создания holdout):** `38e659597bd658dfbd70678478d86f7250d83fdf`.
- **Файл holdout:** `data/fixtures/holdout_multidomain.json` (`n = 48`, по `6` вакансий в `8` доменах).
- **SHA-256 файла holdout (канонический LF):** `059a4eae95565ad11b99c87570fb3874e0b28a5a4be74876b97e2213857de412` (RFC 8785 JCS SHA-256: `b52eef44ec2ddb902d33e6a35dbc8a0313314e415a2a1548a278b72457efb429`; проверяется fail-closed в `verify_holdout_bytes()` и `scripts/lint_claims.py`). _(Примечание аудита: исходно записанный на Windows хэш `db459157…a3f3` относился к CRLF-представлению того же коммита `5888a29d`; с `v1.16.0` для файла закреплено `eol=lf` в `.gitattributes`.)_
- **Команда:** `hh-agent eval-sandbox --holdout --k 5` (однократный прогон, параметры не менялись).
- **Наблюдаемые значения (`tie_averaged_ndcg` / сырой `nDCG@5`):**
  - `baseline_tier1_only`: `0.8494 / 0.9445` (`ranked = 48`)
  - `filtered_tier1`: `0.8494 / 0.9445` (`ranked = 25`)
  - `tuned_cascade_judge` (без защиты): `0.6351 / 0.6863` (`ranked = 25`, падение `-0.2143` к `filtered_tier1`)
  - `selective_cascade`: `0.8494 / 0.9445` (`ranked = 25`, `abstained = 25/25 = 100.0%`, `batch_mixed_domain = true`)
- **Проверка гипотез:** `H1` выполнена формально (`PASS_NON_INFERIOR_AND_BEATS_UNGUARDED`: `delta_vs_filtered_tier1 = 0.0`, `delta_vs_tuned = +0.2143`), `H2` выполнена (`IT: 1.0000 / 1.0000` против `0.9891 / 0.9891`; `mixed: 0.8613 / 0.8613` == `filtered_tier1`).
- **Честная интерпретация:** на смешанном holdout выигрыш селективного каскада достигнут **исключительно за счёт отказа от пересортировки (`100%` abstention)** и возврата к `filtered_tier1`, а не за счёт улучшения качества ранжирования относительно `filtered_tier1`. Пересортировка судьи не имеет доказанного преимущества над `filtered_tier1` на смешанных лентах и остаётся выключенной для них.
