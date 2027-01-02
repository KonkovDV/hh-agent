# PROVENANCE — происхождение идей и модулей

`hh-agent` — самостоятельный open-source проект. Идеи и стандартные алгоритмы заимствованы из
публичных спецификаций и открытых практик; код написан для репозитория и покрыт тестами.

- **RFC 8785 (JCS), RFC 6962/9162 (Merkle), RFC 8032 (Ed25519), W3C VC 2.0 / eddsa-jcs-2022** —
  реализации в `src/hh_agent/safety/` с векторами и кросс-проверкой в тестах.
- **FSRS-6** — открытая модель интервального повторения (open-spaced-repetition); в `interview_prep.py`
  используется собственный stdlib-планировщик с 21 параметром.
- **Методы оценки:** TOST (Schuirmann, 1987), bootstrap, sign-flip, Wilson interval, isotonic PAVA,
  split conformal (Vovk et al.; Angelopoulos & Bates), Thompson sampling, Gwet AC1 и Cohen κ —
  формулы реализованы локально в `application/` и проверяются property-тестами.
- **Внешние ориентиры:** репозитории `KonkovDV` (`Mandat`, `AeroBIM`, `Kontur`, `Provero`, `Svod`,
  `Vesta`, `OMEGA-MATH`, `fsp-talent`, `Poruchenie`) использованы как образцы инженерных практик;
  см. [docs/31](docs/31_CROSS_REPO_SOTA_SYNTHESIS_2027.md).
- **Данные:** синтетические фикстуры; ESCO-RU атрибуция — в [NOTICE.md](NOTICE.md).

История изменений и проверяемые утверждения: [CHANGELOG.md](CHANGELOG.md),
[CLAIMS_REGISTRY.md](CLAIMS_REGISTRY.md).
