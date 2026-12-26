---
title: "ADR-002 — HITL по умолчанию, двойной guard и подписанные мандаты"
status: accepted
date: "2026-12-26"
last_updated: "2026-12-26"
---

# ADR-002: HITL по умолчанию, двойной guard и подписанные мандаты

[← Список ADR](README.md) · [Карта документов](../README.md)

## Контекст

Публичный applicant `POST /negotiations` на `hh.ru` ограничен с декабря 2025 года, а ошибочная или повторная отправка отклика портит репутацию кандидата и сжигает квоты работодателей. Кроме того, при таймауте сети наивный retry вызывает дубликаты.

## Решение

1. **HITL по умолчанию (`mode = "approval"`).** Реальная автоподача невозможна без одновременного выполнения трёх условий: `enable_real_apply=true`, `auto_apply_enabled=true` и `score >= auto_min_score` (`C-02`).
2. **Подписанный мандат (`MandateAuthority`).** Одобрение привязывается криптографически (HMAC-SHA256) к `vacancy_id`, `resume_id`, `SHA-256(cover_letter)`, сроку действия и одноразовому `nonce`, который не сжигается при неверной подписи или подмене хэша ([`mandate_outbox.py`](../../src/hh_agent/safety/mandate_outbox.py), `C-23`).
3. **Атомарный FSM и Outbox.** Переходы фиксируются в одной ACID-транзакции (`commit_transition_atomic`) вместе с `state_events`, `seen`, `employer_cooldowns`, `outbox_events` (идемпотентный ключ `submit:<vacancy_id>`) и `manual_queue` (`C-30`).
4. **Неопределённость не равна успеху.** Таймаут или обрыв `POST` переводит запись в `UNCERTAIN`, резервирует слот в 24-часовом лимите и открывает `CircuitBreaker` (`C-03`).
5. **Fail-closed при барьерах `hh.ru`.** Любые `403`, `captcha_required`, `has_test` и внешние `response_url` переводят вакансию в `PAUSED_HUMAN_ACTION` / `manual_queue` без попыток обхода.

## Последствия

- Исключается скрытая отправка изменённого письма после одобрения человеком.
- Повторный запуск батча или сбой сети не порождают двойные записи.
- В режиме по умолчанию кандидат отправляет финальный отклик вручную по карточке из `outputs/review_queue/` или Web UI / Telegram.
