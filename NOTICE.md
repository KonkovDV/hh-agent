# NOTICE — сторонние данные и атрибуция

`hh-agent` распространяется под лицензией MIT (см. [LICENSE](LICENSE)).

## ESCO-RU snapshot

Файл `src/hh_agent/data/esco_ru_snapshot.csv` содержит офлайн-снимок таксономии ESCO-RU
(101 токен), полученный из открытых данных ESCO (European Skills, Competences,
Qualifications and Occupations), распространяемых под лицензией
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Атрибуция: European Commission,
ESCO taxonomy; изменения: нормализация и ограничение подмножества токенов (SHA-256-пин
проверяется в тестах).

## Другие данные

Учебные примеры в `data/fixtures/` и `examples/` синтетические; бренды и реальные
организации в них не используются (проверяется `tests/test_architecture_boundaries.py`).
Внешние стандарты (RFC 8785, RFC 6962/9162, RFC 8032, W3C VC 2.0, SARIF 2.1.0, in-toto v1)
упомянуты как спецификации, их текст не включается в пакет.
