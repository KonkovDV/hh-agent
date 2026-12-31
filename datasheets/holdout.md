# Datasheet: `holdout_multidomain.json`

Формат: Datasheet for Datasets (Gebru et al.).  
Связанные документы: [пре-регистрация](../docs/preregistration.md), [методика оценки](../docs/evaluation.md), [карточка модели судьи](../model_cards/judge.md), [реестр утверждений](../CLAIMS_REGISTRY.md).

## 1. Назначение (Motivation)

Набор создан для **однократной независимой проверки** пре-регистрированного селективного каскада (`selective_cascade` против `filtered_tier1` и `tuned_cascade_judge`) на задаче ранжирования разнородных вакансий. Предыдущие два учебных набора (`sandbox_dataset.json`, `n=20`; `sandbox_multidomain.json`, `n=30`) использовались для разведки и не могли служить доказательством качества.

- **Файл:** `data/fixtures/holdout_multidomain.json`.
- **Контрольная сумма SHA-256:** `db45915715b3c31f638950b63f223ba89e692f59ef39e5e0d82441e0a4f6a3f3`.
- **Коммит пре-регистрации (до создания файла):** `38e659597bd658dfbd70678478d86f7250d83fdf`.

## 2. Состав (Composition)

- **Размер:** `n = 48` синтетических вакансий (`6` записей на каждый из `8` доменов).
- **4 новых домена (отсутствовали в `sandbox_multidomain.json`):** `product_erp`, `sales_bizdev`, `finance_accounting`, `hr_legal`.
- **4 домена со свежими формулировками:** `backend`, `bioinformatics`, `devops_sre`, `data_ml`.
- **Связанный профиль:** `data/fixtures/candidate_profile.example.json` (учебный профиль без реальных ПДн).
- **Опорное время оценки:** `2026-12-26T18:00:00+03:00`.
- **Пересечение с dev-наборами:** `0` (`vacancy_id` вида `ho_*`, без совпадений с `sb_*` и `md_*`).
- **Допустимые значения `ground_truth_outcome`:** `invited` (выигрыш `3.0`), `considered` (`1.0`), `rejected` (`0.0`), `irrelevant` (`0.0`).

## 3. Схема записи

| Поле | Тип | Описание |
|---|---|---|
| `domain` | `str` | Код одного из 8 профессиональных доменов |
| `ground_truth_outcome` | `str` | Синтетический исход для расчёта `nDCG@5` |
| `vacancy.vacancy_id` | `str` | Уникальный синтетический идентификатор (`ho_*`) |
| `vacancy.employer_id` / `employer_name` | `str` | Вымышленная организация («Учебный Холдинг №XX») |
| `vacancy.title` / `description` | `str` | Синтетический заголовок и описание требований |
| `vacancy.key_skills` | `list[str]` | Список навыков в формулировках вакансии |
| `vacancy.salary` | `object` | Вилка `from_amount`, `to_amount`, `currency`, `gross` |

## 4. Сбор и приватность (Collection & Privacy)

- Все объявления полностью **синтетические**, сгенерированы для воспроизводимых локальных проверок.
- **Zero-PII:** нет реальных кандидатов, телефонов, почт, Telegram-аккаунтов, коммерческих тайн или текстов живых работодателей.
- **Автоматическая гигиена:** `tests/test_architecture_boundaries.py::test_all_fixtures_are_fictitious` сканирует все `data/fixtures/*.json` на отсутствие реальных брендов и организаций.

## 5. Правила использования и известные ограничения

- **Однократное раскрытие (Single-Reveal):** после запуска `hh-agent eval-sandbox --holdout --k 5` запрещено менять метки `holdout_multidomain.json` или переподбирать пороги (`t_dom=0.25`, `min_criteria=5`, `tier1_blend_weight=0.5`, `dominant_share_threshold=0.50`).
- **Отсутствие человеческой κ-сверки:** метки набора синтетические. Независимая разметка двумя людьми с расчётом Cohen's κ через `hh-agent blind-eval export|reconcile|evaluate` **ещё не выполнена** и остаётся обязательным шагом перед изменением политики по умолчанию на реальных данных.
- **Лицензия и распространение:** часть репозитория `hh-agent` (MIT). Данные не предназначены для оценки вероятности найма на живом рынке труда.
