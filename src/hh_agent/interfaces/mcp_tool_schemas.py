"""Static JSON schemas for MCP tools (catalog extracted from MCPToolRegistry)."""

from __future__ import annotations

from typing import Any, Final

_VACANCY_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "vacancy_id": {"type": "string"},
        "employer_id": {"type": "string"},
        "employer_name": {"type": "string"},
        "title": {"type": "string"},
        "area": {"type": "string"},
        "work_format": {"type": "string"},
        "professional_role": {"type": "string"},
        "key_skills": {"type": "array", "items": {"type": "string"}},
        "description": {"type": "string"},
        "published_at": {"type": "string"},
        "salary": {"type": ["object", "null"]},
        "has_test": {"type": "boolean"},
        "response_url": {"type": ["string", "null"]},
        "response_letter_required": {"type": "boolean"},
        "archived": {"type": "boolean"},
    },
    "additionalProperties": True,
}


def build_full_tool_schemas() -> list[dict[str, Any]]:
    return [
            {
                "name": "score_vacancy",
                "description": "Выполняет Tier 1 + Mirror HH-Judge оценку вакансии против профиля кандидата.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancy": _VACANCY_SCHEMA},
                    "required": ["vacancy"],
                },
            },
            {
                "name": "select_resume_slot",
                "description": "Подбирает наиболее сфокусированный ResumeSlot из Единого профиля (с учётом dilution_penalty).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancy": _VACANCY_SCHEMA},
                    "required": ["vacancy"],
                },
            },
            {
                "name": "draft_cover_letter",
                "description": "Генерирует адресное письмо по EvidenceFact и проверяет его через Anti-Slop линтер.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancy": _VACANCY_SCHEMA},
                    "required": ["vacancy"],
                },
            },
            {
                "name": "lint_cover_letter",
                "description": "Проверяет готовое письмо на AI-штампы, 4-gram копипасту JD, Truth Grounding и длину.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy": _VACANCY_SCHEMA,
                        "cover_letter": {"type": "string"},
                    },
                    "required": ["vacancy", "cover_letter"],
                },
            },
            {
                "name": "draft_chat_reply",
                "description": "Готовит цитируемый ответ для ИИ-чата работодателя на hh.ru или эскалирует человеку.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy_id": {"type": "string"},
                        "question": {"type": "string"},
                    },
                    "required": ["question"],
                },
            },
            {
                "name": "audit_unified_profile",
                "description": "Аудирует Единый профиль hh.ru (свежесть 42 дн., открытые роли, глаголы, кросс-мутация).",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "get_funnel_stats",
                "description": "Возвращает агрегированную статистику воронки откликов из SQLite БД.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "osint_employer",
                "description": "Строит досье работодателя по соседним вакансиям (инфра-стек, ограничения, ghost vs deficit, ИНН).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": _VACANCY_SCHEMA,
                        "all_vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                        "inn": {"type": "string"},
                    },
                    "required": ["target", "all_vacancies"],
                },
            },
            {
                "name": "rank_vacancies_rrf",
                "description": "Ранжирует пакет вакансий через Okapi BM25 + 4-сигнальный Reciprocal Rank Fusion (k=60).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancies": {"type": "array", "items": _VACANCY_SCHEMA}},
                    "required": ["vacancies"],
                },
            },
            {
                "name": "export_a2a_agent_card",
                "description": "Экспортирует zero-PII 2027 A2A Agent Card и W3C VC 2.0 Claim Bundle.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "plan_daily_portfolio",
                "description": "Формирует суточный precision-first портфель откликов по marginal_ev, тирам и backpressure.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                        "regime": {"type": "string"},
                        "active_interviews_week": {"type": "integer"},
                        "active_pending_reviews": {"type": "integer"},
                    },
                    "required": ["vacancies"],
                },
            },
            {
                "name": "diagnose_funnel",
                "description": "Диагностирует утечки воронки по 8 читателям hh.ru и выдаёт рекомендации / паузу отправки.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "by_state": {"type": "object"},
                        "avg_chat_sla_min": {"type": "number"},
                    },
                },
            },
            {
                "name": "compute_recourse",
                "description": "Ищет минимальный путь к целевому Tier1-скору только через изменяемые действия кандидата.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy": _VACANCY_SCHEMA,
                        "target_score": {"type": "number"},
                    },
                    "required": ["vacancy"],
                },
            },
            {
                "name": "verify_with_notary",
                "description": "Независимая fail-closed проверка пакета вакансий, политики и (опционально) черновиков писем (OFF == ON, изоляция от application).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                        "drafts": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "vacancy_id": {"type": "string"},
                                    "resume_id": {"type": "string"},
                                    "cover_letter": {"type": "string"},
                                    "cited_fact_ids": {"type": "array", "items": {"type": "string"}},
                                    "letter_style": {"type": "string"},
                                    "lint_passed": {"type": "boolean"},
                                    "lint_result": {"type": "object"},
                                    "evidence": {"type": "array", "items": {"type": "object"}},
                                },
                                "required": ["vacancy_id", "resume_id", "cover_letter"],
                            },
                        },
                    },
                    "required": ["vacancies"],
                },
            },
            {
                "name": "export_sarif_audit",
                "description": "Экспортирует OASIS SARIF 2.1.0 отчёт по аудиту профиля и (опционально) диагностике воронки.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"by_state": {"type": "object"}},
                },
            },
            {
                "name": "audit_system_seams",
                "description": "Комплексный 5-линзовый самоаудит швов (монотонность Tier1, профиль, холдинги, ТК РФ сигналы, БД).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancies": {"type": "array", "items": _VACANCY_SCHEMA}},
                    "required": ["vacancies"],
                },
            },
            {
                "name": "adapt_resume_ats",
                "description": "Zero-fabrication адаптация резюме под вакансию с ATS Readiness Score /10 и одноколоночным Markdown/HTML.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"vacancy": _VACANCY_SCHEMA},
                    "required": ["vacancy"],
                },
            },
            {
                "name": "build_interview_prep",
                "description": "План встречи, вопросы и основания для тренировки по выбранной роли.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy": _VACANCY_SCHEMA,
                        "interview_role": {"type": "string", "enum": ["technical", "manager", "hr", "ai"]},
                    },
                    "required": ["vacancy"],
                },
            },
            {
                "name": "parse_telegram_vacancy",
                "description": "Парсит сырой пост вакансии из Telegram-канала в модель Vacancy и выполняет 9-факторный Red-Flag анализ.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "raw_text": {"type": "string"},
                        "channel": {"type": "string"},
                    },
                    "required": ["raw_text"],
                },
            },
            {
                "name": "get_kanban_board",
                "description": "Группирует записи воронки SQLite в 5 колонок канбан-доски с SLA-напоминаниями.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "simulate_hh_8_readers",
                "description": "Цифровой двойник всех 8 читателей hh.ru: обратный Deep Search, атомарность цитат, стаж, карточка 6–8 сек, мультипликативная выживаемость и рычаги роста.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy": _VACANCY_SCHEMA,
                        "resume_id": {"type": "string"},
                    },
                    "required": ["vacancy"],
                },
            },
            {
                "name": "analyze_career_gap",
                "description": "Направленный граф навыков (SKILL_IMPLIES): находит единственный недостающий навык, открывающий максимум вакансий.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                    },
                    "required": ["vacancies"],
                },
            },
            {
                "name": "get_market_pulse_and_quartiles",
                "description": "Рыночные квартили net RUB (порог MIN_CELL=5, календарный МРОТ (28 935 ₽ с 01.01.2027, 357-ФЗ, 27 093 ₽ в 2026 году), wide fork >3.5x) и пульс воронки (текущее окно vs предыдущее).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                        "days": {"type": "integer", "minimum": 1, "maximum": 365},
                    },
                },
            },
            {
                "name": "compare_offers_and_scorecard",
                "description": "6-мерная оценка вакансий/офферов (1..5, A–F) с Net НДФЛ, направленным стеком, 8-Reader Twin и объяснением neighbor_edge.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancies": {"type": "array", "items": _VACANCY_SCHEMA},
                        "relocation_ready": {"type": "boolean"},
                    },
                    "required": ["vacancies"],
                },
            },
            {
                "name": "adapt_interview_story",
                "description": "Адаптирует STAR+R историю из Story Bank строго по fact_ids профиля (Zero-Fabrication, draft-only, Zero-PII).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "fact_ids": {"type": "array", "items": {"type": "string"}},
                        "reflection": {"type": "string"},
                        "require_verified": {"type": "boolean"},
                    },
                    "required": ["question"],
                },
            },
            {
                "name": "plan_followup_schedule",
                "description": "Рассчитывает график follow-up (3/7/14 дней) в режиме draft-only без отправки; блокируется на PAUSED_HUMAN_ACTION.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "vacancy_id": {"type": "string"},
                        "state": {"type": "string"},
                        "submitted_at": {"type": "string"},
                        "updated_at": {"type": "string"},
                        "stage_override": {"type": "string"},
                        "now": {"type": "string"},
                    },
                },
            },
            {
                "name": "analyze_contract_clauses",
                "description": "Классифицирует формулировки договора (comp, benefits, IP, non-compete, termination, equity) и формирует вопросы юристу (без юрсовета).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"contract_text": {"type": "string"}},
                    "required": ["contract_text"],
                },
            },
            {
                "name": "compute_salary_gap",
                "description": "Рассчитывает разрыв между желаемым, заявленным и предложенным доходом в целых рублях net без округления.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "desired_net_rub": {"type": "integer", "minimum": 1},
                        "offered_amount": {"type": "integer", "minimum": 1},
                        "advertised_amount": {"type": ["integer", "null"]},
                        "competing_amount": {"type": ["integer", "null"]},
                        "currency": {"type": "string"},
                        "gross": {"type": "boolean"},
                        "same_market": {"type": "boolean"},
                    },
                    "required": ["desired_net_rub", "offered_amount"],
                },
            },
        ]
