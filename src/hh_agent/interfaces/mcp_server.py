"""MCPToolRegistry: JSON-RPC 2.0 MCP-сервер (stdio NDJSON/Content-Length + Streamable HTTP, v1.21.1).

Поддерживает версии спецификации MCP ``2025-11-25``, ``2025-06-18``, ``2025-03-26``, ``2024-11-05``:
- 28 инструментов с ``annotations.readOnlyHint=True``, строгими ``inputSchema`` и ``structuredContent``;
- 6 статических Zero-PII ресурсов и шаблон ``hh-agent://slots/{resume_id}``;
- 4 готовых рабочих сценария (``prompts/list``, ``prompts/get``);
- корректное игнорирование уведомлений (``notifications/initialized``, ``notifications/cancelled``);
- двойной бинарный framing (``Content-Length`` и NDJSON) на чистом Python 3.12+ stdlib.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict
from functools import cached_property
from pathlib import Path
from typing import Any, BinaryIO, Final, TextIO

from hh_agent import __version__
from hh_agent.application.a2a_protocol import ROLE_ANALYST_TOOLS, ROLE_PREP_TOOLS, ROLE_SCOUT_TOOLS
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.employer_osint import (
    EmployerGroupResolver,
    EmployerOSINTEngine,
    detect_tk_rf_risk_signals,
)
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.freshness import UnifiedProfileAuditor
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.application.market_intelligence import (
    compare_offers,
    compute_funnel_pulse,
    compute_salary_quartiles,
)
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.offer_stage import ContractCompanion, SalaryGapAnalyzer
from hh_agent.application.online_quota import ActionableRecourseEngine, verify_tier1_monotonicity
from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
)
from hh_agent.application.radar_tools import (
    KanbanTrackerEngine,
    TelegramVacancyParser,
    VacancyRedFlagDetector,
)
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.application.rrf_ranker import ReciprocalRankFusionRanker
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.application.skill_graph import analyze_career_gap
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    ChatQuestion,
    LetterEvidence,
    LintResult,
    parse_iso_dt,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, vacancy_from_dict
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.safety.notary import verify_application_package

from .attestation_export import build_sarif_report
from .mcp_framing import FramingError, read_frame
from .protocol_2027 import build_a2a_agent_card, build_public_claim_summary, redact_public_fields

DEFAULT_MCP_PROTOCOL_VERSION: Final = "2025-11-25"
SUPPORTED_MCP_PROTOCOL_VERSIONS: Final[tuple[str, ...]] = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
SERVER_NAME: Final = "hh-agent"
SERVER_VERSION: Final = __version__


def _compact_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


_LIMITS_FALLBACK_MD: Final = (
    "# Границы hh-agent MCP\n\n"
    "- Все 28 инструментов работают в режиме чтения и подготовки черновиков (readOnlyHint=true).\n"
    "- Ресурсы `hh-agent://...` не содержат ФИО, email, телефон и Telegram-хэндлы.\n"
    "- Все выводы опираются на факты профиля CandidateProfile.evidence_facts.\n"
    "- Финальная отправка отклика требует явного подтверждения человека (HITL).\n"
)

_READ_ONLY_ANNOTATIONS: Final[dict[str, bool]] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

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

_STATIC_RESOURCES: Final[tuple[dict[str, str], ...]] = (
    {
        "uri": "hh-agent://profile/summary",
        "name": "Candidate profile summary (Zero-PII)",
        "description": "Сводка слотов резюме, подтверждённых навыков и числа фактов без ФИО и контактов.",
        "mimeType": "application/json",
    },
    {
        "uri": "hh-agent://policy/current",
        "name": "Active ApplicationPolicy",
        "description": "Текущие guard-флаги, лимиты, пороги и настройки безопасности.",
        "mimeType": "application/json",
    },
    {
        "uri": "hh-agent://a2a/agent-card",
        "name": "A2A Agent Card and claim counts",
        "description": "Карточка агента и число записей по источникам без текста фактов.",
        "mimeType": "application/json",
    },
    {
        "uri": "hh-agent://funnel/stats",
        "name": "SQLite funnel statistics",
        "description": "Агрегированная статистика состояний воронки откликов.",
        "mimeType": "application/json",
    },
    {
        "uri": "hh-agent://kanban/board",
        "name": "Kanban board snapshot",
        "description": "Группировка откликов в 5 колонок канбан-доски и SLA-напоминания.",
        "mimeType": "application/json",
    },
    {
        "uri": "hh-agent://governance/limits",
        "name": "Compliance boundaries and limits",
        "description": "Границы системы, список not_checked и запреты комплаенса (LIMITS.md).",
        "mimeType": "text/markdown",
    },
)

_RESOURCE_TEMPLATES: Final[tuple[dict[str, str], ...]] = (
    {
        "uriTemplate": "hh-agent://slots/{resume_id}",
        "name": "ResumeSlot details (Zero-PII)",
        "description": "Метаданные конкретного слота резюме, навыки и идентификаторы фактов без ПДн.",
        "mimeType": "application/json",
    },
)

_PROMPT_DEFINITIONS: Final[tuple[dict[str, Any], ...]] = (
    {
        "name": "triage_vacancy",
        "description": "4-шаговый комплаентный разбор вакансии (8 читателей → скоринг → нотариус → черновик письма).",
        "arguments": [
            {
                "name": "vacancy_id",
                "description": "Необязательный идентификатор вакансии для контекста.",
                "required": False,
            }
        ],
    },
    {
        "name": "plan_precision_day",
        "description": "Сборка дневного precision-first плана (аудит профиля → диагностика воронки → портфель).",
        "arguments": [
            {
                "name": "regime",
                "description": "Режим поиска (niche_sniper | core_precision | balanced | explore).",
                "required": False,
            }
        ],
    },
    {
        "name": "prepare_for_interview",
        "description": "Предварительная подготовка к интервью строго по реальным фактам (без live-подсказок).",
        "arguments": [
            {
                "name": "vacancy_title",
                "description": "Необязательное название целевой роли.",
                "required": False,
            }
        ],
    },
    {
        "name": "audit_hh_profile_8_readers",
        "description": "Аудит Единого профиля hh.ru и поиск минимального пути усиления (Recourse).",
        "arguments": [
            {
                "name": "resume_id",
                "description": "Необязательный идентификатор слота резюме.",
                "required": False,
            }
        ],
    },
)


def _jsonrpc_error(request_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _jsonrpc_result(request_id: object, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


TOOL_PROFILES = {
    "core": ("parse_telegram_vacancy", "score_vacancy", "select_resume_slot", "simulate_hh_8_readers",
             "analyze_career_gap", "verify_with_notary", "build_interview_prep"),
    "scout": ROLE_SCOUT_TOOLS, "analyst": ROLE_ANALYST_TOOLS, "prep": ROLE_PREP_TOOLS, "full": (),
}


class MCPToolRegistry:
    """Лёгкий stdlib-реестр инструментов, ресурсов и промптов Model Context Protocol (MCP)."""

    def __init__(
        self,
        policy: ApplicationPolicy | None = None,
        profile: CandidateProfile | None = None,
        db_path: str | None = None,
        *,
        tool_profile: str = "full",
    ) -> None:
        if tool_profile not in TOOL_PROFILES:
            raise ValueError("Unknown MCP tool profile")
        self.tool_profile = tool_profile
        self.policy = policy or ApplicationPolicy()
        self.profile = profile
        self.db_path = db_path
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "score_vacancy": self._tool_score_vacancy,
            "select_resume_slot": self._tool_select_resume_slot,
            "draft_cover_letter": self._tool_draft_cover_letter,
            "lint_cover_letter": self._tool_lint_cover_letter,
            "draft_chat_reply": self._tool_draft_chat_reply,
            "audit_unified_profile": self._tool_audit_unified_profile,
            "get_funnel_stats": self._tool_get_funnel_stats,
            "osint_employer": self._tool_osint_employer,
            "rank_vacancies_rrf": self._tool_rank_vacancies_rrf,
            "export_a2a_agent_card": self._tool_export_a2a_agent_card,
            "plan_daily_portfolio": self._tool_plan_daily_portfolio,
            "diagnose_funnel": self._tool_diagnose_funnel,
            "compute_recourse": self._tool_compute_recourse,
            "verify_with_notary": self._tool_verify_with_notary,
            "export_sarif_audit": self._tool_export_sarif_audit,
            "audit_system_seams": self._tool_audit_system_seams,
            "adapt_resume_ats": self._tool_adapt_resume_ats,
            "build_interview_prep": self._tool_build_interview_prep,
            "parse_telegram_vacancy": self._tool_parse_telegram_vacancy,
            "get_kanban_board": self._tool_get_kanban_board,
            "simulate_hh_8_readers": self._tool_simulate_hh_8_readers,
            "analyze_career_gap": self._tool_analyze_career_gap,
            "get_market_pulse_and_quartiles": self._tool_get_market_pulse_and_quartiles,
            "compare_offers_and_scorecard": self._tool_compare_offers_and_scorecard,
            "adapt_interview_story": self._tool_adapt_interview_story,
            "plan_followup_schedule": self._tool_plan_followup_schedule,
            "analyze_contract_clauses": self._tool_analyze_contract_clauses,
            "compute_salary_gap": self._tool_compute_salary_gap,
        }

        if tool_profile != "full":
            self._handlers = {name: self._handlers[name] for name in TOOL_PROFILES[tool_profile]}
            if tool_profile == "core":
                self._handlers["discover_tools"] = self._discover_tools

    @cached_property
    def _llm(self) -> LocalHeuristicLLMProvider:
        return LocalHeuristicLLMProvider()

    @cached_property
    def _tier1(self) -> Tier1HybridScorer:
        return Tier1HybridScorer()

    @cached_property
    def _selector(self) -> ResumeSlotSelector:
        return ResumeSlotSelector(self.policy.dilution_penalty_weight)

    @cached_property
    def _judge(self) -> MirrorHHJudge:
        return MirrorHHJudge(self._llm, self.policy)

    @cached_property
    def _linter(self) -> AntiSlopLinter:
        return AntiSlopLinter(self.policy)

    @cached_property
    def _cover_gen(self) -> CoverLetterGenerator:
        return CoverLetterGenerator(self._llm, self._linter)

    @cached_property
    def _copilot(self) -> EmployerChatCoPilot:
        return EmployerChatCoPilot(self._llm)

    @cached_property
    def _auditor(self) -> UnifiedProfileAuditor:
        return UnifiedProfileAuditor()

    @cached_property
    def _osint(self) -> EmployerOSINTEngine:
        return EmployerOSINTEngine()

    @cached_property
    def _rrf(self) -> ReciprocalRankFusionRanker:
        return ReciprocalRankFusionRanker()

    @cached_property
    def _planner(self) -> PrecisionPortfolioPlanner:
        return PrecisionPortfolioPlanner(self._osint, self._rrf, self._tier1)

    @cached_property
    def _diagnostics(self) -> FunnelDiagnosticsEngine:
        return FunnelDiagnosticsEngine()

    @cached_property
    def _recourse(self) -> ActionableRecourseEngine:
        return ActionableRecourseEngine(self._tier1)

    @cached_property
    def _resume_adapter(self) -> ZeroFabricationResumeAdapter:
        return ZeroFabricationResumeAdapter(self._selector)

    @cached_property
    def _interview_prep(self) -> InterviewPrepEngine:
        return InterviewPrepEngine(self._llm)

    @cached_property
    def _tg_parser(self) -> TelegramVacancyParser:
        return TelegramVacancyParser()

    @cached_property
    def _red_flags(self) -> VacancyRedFlagDetector:
        return VacancyRedFlagDetector()

    @cached_property
    def _kanban(self) -> KanbanTrackerEngine:
        return KanbanTrackerEngine()

    @cached_property
    def _hh_twin(self) -> HH8ReaderDigitalTwin:
        return HH8ReaderDigitalTwin(
            self.policy,
            slot_selector=self._selector,
            tier1_scorer=self._tier1,
        )

    def _discover_tools(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"active": self.tool_profile, "profiles": {k: v for k, v in TOOL_PROFILES.items() if k != "full"},
                "full": "All role tools. Restart with --tool-profile to switch."}

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = [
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
        if self.tool_profile == "core":
            tools.append({
                "name": "discover_tools", "description": "List role profiles and tool names without switching profiles.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            })
        tools = [tool for tool in tools if tool["name"] in self._handlers]
        for tool in tools:
            tool["annotations"] = dict(_READ_ONLY_ANNOTATIONS)
        return tools

    def list_resources(self) -> list[dict[str, str]]:
        return [dict(item) for item in _STATIC_RESOURCES]

    def list_resource_templates(self) -> list[dict[str, str]]:
        return [dict(item) for item in _RESOURCE_TEMPLATES]

    def list_prompts(self) -> list[dict[str, Any]]:
        return [dict(item) for item in _PROMPT_DEFINITIONS]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handler = self._handlers.get(name)
        if handler is None:
            raise KeyError(f"Неизвестный MCP-инструмент: {name}")
        return handler(arguments)

    def handle_message(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        if request.get("jsonrpc") != "2.0":
            return _jsonrpc_error(request.get("id"), -32600, "Invalid jsonrpc version")
        method = request.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(request.get("id"), -32600, "Missing method")

        is_notification = "id" not in request
        req_id = request.get("id")
        raw_params = request.get("params")
        params: Mapping[str, Any] = raw_params if isinstance(raw_params, Mapping) else {}

        if method in {"notifications/initialized", "notifications/cancelled"} or is_notification:
            return None

        if method == "initialize":
            client_version = str(params.get("protocolVersion") or "").strip()
            chosen_version = (
                client_version
                if client_version in SUPPORTED_MCP_PROTOCOL_VERSIONS
                else DEFAULT_MCP_PROTOCOL_VERSION
            )
            return _jsonrpc_result(
                req_id,
                {
                    "protocolVersion": chosen_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": {"name": "hh-agent", "version": "1.21.1"},
                    "instructions": (
                        f"Read-only & advisory hh-agent MCP server (profile={self.tool_profile}, {len(self._handlers)} tools). "
                        "All tools analyze vacancies, "
                        "simulate hh.ru readers, and draft zero-fabrication artifacts without mutating "
                        "hh.ru state or submitting applications. Final submission requires explicit human HITL approval."
                    ),
                },
            )
        if method == "ping":
            return _jsonrpc_result(req_id, {})
        if method == "tools/list":
            return _jsonrpc_result(req_id, {"tools": self.list_tools()})
        if method == "tools/call":
            return self._handle_tools_call(req_id, params)
        if method == "resources/list":
            return _jsonrpc_result(req_id, {"resources": self.list_resources()})
        if method == "resources/templates/list":
            return _jsonrpc_result(req_id, {"resourceTemplates": self.list_resource_templates()})
        if method == "resources/read":
            return self._handle_resources_read(req_id, params)
        if method == "prompts/list":
            return _jsonrpc_result(req_id, {"prompts": self.list_prompts()})
        if method == "prompts/get":
            return self._handle_prompts_get(req_id, params)
        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    def handle_jsonrpc_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        return self.handle_message(request)

    def _handle_tools_call(self, req_id: object, params: Mapping[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("name") or "").strip()
        if tool_name not in self._handlers:
            return _jsonrpc_error(req_id, -32602, f"Invalid params: unknown tool {tool_name!r}")
        raw_args = params.get("arguments")
        tool_args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        try:
            output = self.call_tool(tool_name, tool_args)
        except (ValueError, KeyError, LookupError, FileNotFoundError, RuntimeError, TypeError) as exc:
            err_payload = {"error": str(exc), "read_only": True}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [{"type": "text", "text": _compact_json(err_payload)}],
                    "isError": True,
                },
            )
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": _compact_json(output)}],
                "structuredContent": output,
                "isError": False,
            },
        )

    def _handle_resources_read(self, req_id: object, params: Mapping[str, Any]) -> dict[str, Any]:
        uri = str(params.get("uri") or "").strip()
        try:
            mime_type, text = self._read_resource(uri)
        except LookupError as exc:
            return _jsonrpc_error(req_id, -32002, str(exc))
        except ValueError as exc:
            return _jsonrpc_error(req_id, -32602, str(exc))
        return _jsonrpc_result(
            req_id,
            {"contents": [{"uri": uri, "mimeType": mime_type, "text": text}]},
        )

    def _read_resource(self, uri: str) -> tuple[str, str]:
        if uri == "hh-agent://profile/summary":
            profile = self._require_profile()
            payload = {
                "candidate_id_hash": hashlib.sha256(profile.candidate_id.encode("utf-8")).hexdigest()[:16],
                "city": profile.city,
                "total_years_experience": profile.total_years_experience,
                "gosuslugi_verified": profile.gosuslugi_verified,
                "verified_skills": [
                    {"skill": vs.skill, "source": vs.source.value} for vs in profile.verified_skills
                ],
                "slots": [
                    {
                        "resume_id": slot.resume_id,
                        "title": slot.title,
                        "professional_role": slot.professional_role,
                        "visible_to_all": slot.visible_to_all,
                        "work_format": slot.work_format,
                        "desired_salary_rub": slot.desired_salary_rub,
                        "skills_count": len(slot.key_skills),
                    }
                    for slot in profile.resume_slots
                ],
                "facts_count": len(profile.evidence_facts),
                "zero_pii": True,
            }
            return "application/json", _compact_json(redact_public_fields(payload, self.profile))

        if uri == "hh-agent://policy/current":
            pol = self.policy
            payload = {
                "mode": pol.mode.value,
                "enable_real_apply": pol.enable_real_apply,
                "auto_apply_enabled": pol.auto_apply_enabled,
                "require_hitl_approval": pol.require_hitl_approval,
                "max_daily_applications": pol.max_daily_applications,
                "max_hourly_applications": pol.max_hourly_applications,
                "min_salary_rub": pol.min_salary_rub,
                "min_tier1_score": pol.min_tier1_score,
                "strong_fit_threshold": pol.strong_fit_threshold,
                "consider_threshold": pol.consider_threshold,
                "allowed_work_formats": list(pol.allowed_work_formats),
                "ru_cloud_only": pol.ru_cloud_only,
                "data_retention_days": pol.data_retention_days,
                "enable_palermo_veto": pol.enable_palermo_veto,
            }
            return "application/json", _compact_json(redact_public_fields(payload, self.profile))

        if uri == "hh-agent://a2a/agent-card":
            payload = self._tool_export_a2a_agent_card({})
            return "application/json", _compact_json(redact_public_fields(payload, self.profile))

        if uri == "hh-agent://funnel/stats":
            if not self.db_path or not Path(self.db_path).exists():
                return "application/json", _compact_json({"configured": False})
            with SQLiteStateRepository(self.db_path) as repo:
                stats = repo.get_funnel_stats()
            return "application/json", _compact_json({"configured": True, **stats})

        if uri == "hh-agent://kanban/board":
            if not self.db_path or not Path(self.db_path).exists():
                return "application/json", _compact_json({"configured": False})
            with SQLiteStateRepository(self.db_path) as repo:
                records = repo.list_applications()
            board = self._kanban.build_board(records)
            payload = {
                "configured": True,
                "total_cards": board.total_cards,
                "columns": {k: [asdict(c) for c in v] for k, v in board.columns.items()},
                "reminders": [asdict(r) for r in board.reminders],
            }
            return "application/json", _compact_json(redact_public_fields(payload, self.profile))

        if uri == "hh-agent://governance/limits":
            limits_path = Path(__file__).resolve().parents[3] / "LIMITS.md"
            text = limits_path.read_text(encoding="utf-8") if limits_path.is_file() else _LIMITS_FALLBACK_MD
            return "text/markdown", text

        if uri.startswith("hh-agent://slots/"):
            resume_id = uri[len("hh-agent://slots/") :].strip()
            if not resume_id or "/" in resume_id:
                raise LookupError(f"Resource not found: {uri}")
            profile = self._require_profile()
            try:
                slot = profile.get_slot(resume_id)
            except KeyError as exc:
                raise LookupError(f"Resource not found: {uri}") from exc
            slot_facts = profile.facts_for_slot(slot)
            payload = {
                "resume_id": slot.resume_id,
                "title": slot.title,
                "professional_role": slot.professional_role,
                "visible_to_all": slot.visible_to_all,
                "work_format": slot.work_format,
                "desired_salary_rub": slot.desired_salary_rub,
                "key_skills": list(slot.key_skills),
                "fact_ids": [f.fact_id for f in slot_facts],
                "fact_categories": sorted({f.category for f in slot_facts}),
                "verified_skills": [
                    {"skill": vs.skill, "source": vs.source.value} for vs in profile.verified_skills
                ],
                "zero_pii": True,
            }
            return "application/json", _compact_json(redact_public_fields(payload, self.profile))

        raise LookupError(f"Resource not found: {uri}")

    def _handle_prompts_get(self, req_id: object, params: Mapping[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "").strip()
        raw_args = params.get("arguments")
        args = raw_args if isinstance(raw_args, Mapping) else {}

        if name == "triage_vacancy":
            vac_id = str(args.get("vacancy_id") or "<vacancy_id>")
            text = (
                f"Выполни 4-шаговый комплаентный разбор вакансии {vac_id}: "
                "1) simulate_hh_8_readers (проверь Pull/Push выживаемость и рычаг #1); "
                "2) score_vacancy (Tier 1 + Mirror HH-Judge + cutoff); "
                "3) verify_with_notary (независимый OFF == ON гейт); "
                "4) draft_cover_letter (строго по EvidenceFact без фабрикации). "
                "Финальную отправку оставь человеку (HITL)."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "4-шаговый разбор вакансии с HITL-границей.",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        if name == "plan_precision_day":
            regime = str(args.get("regime") or SearchRegime.CORE_PRECISION.value)
            text = (
                f"Составь precision-first план дня в режиме '{regime}': "
                "1) audit_unified_profile; "
                "2) diagnose_funnel; "
                "3) plan_daily_portfolio (опирайся на marginal_ev, квоты тиров и backpressure)."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "Дневное precision-first планирование.",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        if name == "prepare_for_interview":
            title = str(args.get("vacancy_title") or "<целевая роль>")
            text = (
                f"Подготовь пакет к собеседованию для роли '{title}' (строго до интервью, без live-подсказок): "
                "1) build_interview_prep (Topic Map, STAR-банк, мок-вопросы, бриф по ЗП); "
                "2) adapt_resume_ats (zero-fabrication переупаковка); "
                "3) osint_employer (проверка контекста работодателя по соседним вакансиям)."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "Предварительная подготовка к интервью.",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        if name == "audit_hh_profile_8_readers":
            rid = str(args.get("resume_id") or "<resume_id>")
            text = (
                f"Проведи аудит слота '{rid}' глазами всех 8 читателей hh.ru: "
                "1) audit_unified_profile; "
                "2) simulate_hh_8_readers (особое внимание на hard_blockers, атомарность цитат и highest_leverage_actions); "
                "3) compute_recourse (минимальные изменяемые шаги усиления)."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "Аудит профиля через 8 читателей и Recourse.",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        return _jsonrpc_error(req_id, -32602, f"Unknown prompt: {name!r}")

    def serve_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                req = json.loads(stripped)
            except json.JSONDecodeError as exc:
                resp: dict[str, Any] | None = _jsonrpc_error(None, -32700, str(exc))
            else:
                if not isinstance(req, dict):
                    resp = _jsonrpc_error(None, -32600, "JSON-RPC message must be an object")
                else:
                    resp = self.handle_message(req)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()

    def serve_stdio_binary(self, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
        in_stream = stdin or sys.stdin.buffer
        out_stream = stdout or sys.stdout.buffer
        while True:
            try:
                incoming = read_jsonrpc_message(in_stream)
            except FramingError as exc:
                write_jsonrpc_message(out_stream, _jsonrpc_error(None, -32700, str(exc)), framed=False)
                return
            except (ValueError, RecursionError) as exc:
                write_jsonrpc_message(out_stream, _jsonrpc_error(None, -32700, f"parse error: {exc}"), framed=False)
                continue
            if incoming is None:
                return
            message, framed = incoming
            response = self.handle_message(message)
            if response is not None:
                write_jsonrpc_message(out_stream, response, framed=framed)

    def _require_profile(self) -> CandidateProfile:
        if self.profile is None:
            raise ValueError("CandidateProfile не передан в MCPToolRegistry")
        return self.profile

    def _tool_score_vacancy(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        t1 = self._tier1.score(vacancy, profile)
        slot = self._selector.select(vacancy, profile).selected_slot
        report = self._judge.evaluate(vacancy, slot, profile)
        return {
            "vacancy_id": vacancy.vacancy_id,
            "tier1_score": t1.score,
            "selected_resume_id": slot.resume_id,
            "judge_score": report.deterministic_score,
            "bucket": report.bucket.value,
            "cutoff_failed": report.cutoff_failed,
            "summary_50_words": report.summary_50_words,
            "rubric_warnings": report.rubric_warnings,
            "proactive_chat_gaps": report.proactive_chat_gaps,
        }

    def _tool_select_resume_slot(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        sel = self._selector.select(vacancy, profile)
        return {
            "selected_resume_id": sel.selected_slot.resume_id,
            "selected_title": sel.selected_slot.title,
            "score": sel.score,
            "candidates": sel.candidates,
        }

    def _tool_draft_cover_letter(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        slot = self._selector.select(vacancy, profile).selected_slot
        report = self._judge.evaluate(vacancy, slot, profile)
        draft = self._cover_gen.draft(vacancy, slot, report, profile)
        return {
            "vacancy_id": draft.vacancy_id,
            "resume_id": draft.resume_id,
            "cover_letter": draft.cover_letter,
            "lint_passed": draft.lint_result.passed,
            "lint_issues": draft.lint_result.issues,
            "cited_fact_ids": draft.cited_fact_ids,
        }

    def _tool_lint_cover_letter(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        result = self._linter.lint(args["cover_letter"], vacancy, profile)
        return {
            "passed": result.passed,
            "issues": result.issues,
            "ai_slop_hits": result.ai_slop_hits,
            "jd_overlap_ratio": result.jd_overlap_ratio,
            "ungrounded_skills": result.ungrounded_skills,
            "char_count": result.char_count,
        }

    def _tool_draft_chat_reply(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        question = ChatQuestion(
            vacancy_id=str(args.get("vacancy_id", "unknown")),
            text=str(args["question"]),
        )
        reply = self._copilot.draft_reply(question, profile)
        return {
            "reply_text": reply.reply_text,
            "cited_fact_ids": reply.cited_fact_ids,
            "needs_human_escalation": reply.needs_human_escalation,
            "escalation_reason": reply.escalation_reason,
            "sla_minutes": reply.sla_minutes,
        }

    def _tool_audit_unified_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        _ = args
        profile = self._require_profile()
        findings = self._auditor.audit(profile)
        return {
            "total_findings": len(findings),
            "findings": [
                {
                    "code": f.code,
                    "severity": f.severity,
                    "target_id": f.target_id,
                    "message": f.message,
                    "recommendation": f.recommendation,
                }
                for f in findings
            ],
        }

    def _tool_get_funnel_stats(self, args: dict[str, Any]) -> dict[str, Any]:
        _ = args
        if not self.db_path:
            return {"error": "db_path_not_configured"}
        with SQLiteStateRepository(self.db_path) as repo:
            return repo.get_funnel_stats()

    def _tool_osint_employer(self, args: dict[str, Any]) -> dict[str, Any]:
        target = vacancy_from_dict(args["target"])
        all_vacs = [vacancy_from_dict(v) for v in args.get("all_vacancies", [])]
        dossier = self._osint.analyze(target, all_vacs, inn=args.get("inn"))
        return {
            "employer_id": dossier.employer_id,
            "employer_name": dossier.employer_name,
            "open_vacancies_count": dossier.open_vacancies_count,
            "inferred_infra_stack": list(dossier.inferred_infra_stack),
            "hidden_constraints": list(dossier.hidden_constraints),
            "salary_transparency_ratio": dossier.salary_transparency_ratio,
            "ghost_status": dossier.ghost_status.value,
            "ghost_reasons": list(dossier.ghost_reasons),
            "inn_valid": dossier.inn_valid,
            "employer_health_score": dossier.employer_health_score,
            "recommended_tier": dossier.recommended_tier.value,
            "expected_value_score": dossier.expected_value_score,
            "sniper_brief": dossier.sniper_brief,
        }

    def _tool_rank_vacancies_rrf(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        ranked = self._rrf.rank(vacs, profile)
        return {
            "ranked": [
                {
                    "vacancy_id": r.vacancy_id,
                    "title": r.title,
                    "rrf_score": r.rrf_score,
                    "bm25_score": r.bm25_score,
                    "tier1_score": r.tier1_score,
                    "ranks": r.ranks,
                }
                for r in ranked
            ]
        }

    def _tool_export_a2a_agent_card(self, args: dict[str, Any]) -> dict[str, Any]:
        _ = args
        profile = self._require_profile()
        return {
            "agentCard": build_a2a_agent_card(profile, self.policy),
            "verifiableCredentials": build_public_claim_summary(profile),
        }

    def _tool_plan_daily_portfolio(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        regime = SearchRegime(str(args.get("regime", SearchRegime.CORE_PRECISION.value)))
        plan = self._planner.build_daily_plan(
            vacs,
            profile,
            regime=regime,
            active_interviews_week=int(args.get("active_interviews_week", 0)),
            active_pending_reviews=int(args.get("active_pending_reviews", 0)),
        )
        return {
            "regime": plan.regime.value,
            "effective_daily_cap": plan.effective_daily_cap,
            "allocated_by_tier": plan.allocated_by_tier,
            "expected_daily_invites": plan.expected_daily_invites,
            "estimated_human_minutes": plan.estimated_human_minutes,
            "stopped_reason": plan.stopped_reason,
            "skipped_reasons": plan.skipped_reasons,
            "selected": [
                {
                    "vacancy_id": item.vacancy_id,
                    "employer_id": item.employer_id,
                    "title": item.title,
                    "tier": item.tier.value,
                    "ghost_status": item.ghost_status.value,
                    "tier1_score": item.tier1_score,
                    "rrf_score": item.rrf_score,
                    "marginal_ev": item.marginal_ev,
                    "expected_invite_prob": item.expected_invite_prob,
                    "estimated_minutes": item.estimated_minutes,
                    "reasons": list(item.reasons),
                }
                for item in plan.selected
            ],
        }

    def _tool_diagnose_funnel(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_state = args.get("by_state")
        if raw_state is None:
            if not self.db_path:
                return {"error": "by_state_or_db_path_required"}
            with SQLiteStateRepository(self.db_path) as repo:
                raw_state = repo.get_funnel_stats().get("by_state", {})
        by_state = {str(k): int(v) for k, v in raw_state.items()}
        sla = float(args["avg_chat_sla_min"]) if args.get("avg_chat_sla_min") is not None else None
        recs = self._diagnostics.diagnose(by_state, avg_chat_sla_min=sla)
        return {
            "by_state": by_state,
            "pause_sending": any(r.pause_sending for r in recs),
            "recommendations": [
                {
                    "code": r.code,
                    "severity": r.severity,
                    "metric_name": r.metric_name,
                    "metric_value": r.metric_value,
                    "message": r.message,
                    "action": r.action,
                    "pause_sending": r.pause_sending,
                }
                for r in recs
            ],
        }

    def _tool_compute_recourse(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        target_score = float(args.get("target_score", 0.75))
        res = self._recourse.find_recourse(vacancy, profile, target_score=target_score)
        return {
            "vacancy_id": res.vacancy_id,
            "initial_score": res.initial_score,
            "target_score": res.target_score,
            "feasible": res.feasible,
            "min_cost": res.min_cost,
            "projected_score": res.projected_score,
            "actions": res.actions,
            "immutable_blockers": res.immutable_blockers,
        }

    def _tool_verify_with_notary(self, args: dict[str, Any]) -> dict[str, Any]:
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        vac_by_id = {v.vacancy_id: v for v in vacs}
        raw_drafts = list(args.get("drafts") or ())
        profile = self._require_profile() if raw_drafts else None
        drafts: list[ApplicationDraft] = []
        for item in raw_drafts:
            cover_letter = str(item.get("cover_letter", ""))
            lint_raw = item.get("lint_result") if isinstance(item.get("lint_result"), dict) else {}
            lint_obj = LintResult(
                passed=False if "passed" not in lint_raw else bool(lint_raw.get("passed")),
                issues=[str(x) for x in (lint_raw.get("issues") or ())],
                ai_slop_hits=[str(x) for x in (lint_raw.get("ai_slop_hits") or ())],
                jd_overlap_ratio=float(lint_raw.get("jd_overlap_ratio", 0.0)),
                ungrounded_skills=[str(x) for x in (lint_raw.get("ungrounded_skills") or ())],
                char_count=int(lint_raw.get("char_count", len(cover_letter))),
            )
            ev_list = tuple(
                LetterEvidence(
                    fact_id=str(raw_ev.get("fact_id", "")),
                    exact_claim=str(raw_ev.get("exact_claim", "")),
                    personal_role=str(raw_ev.get("personal_role", "")),
                    verification_status=str(raw_ev.get("verification_status", "self_declared")),
                    criteria=tuple(str(c) for c in (raw_ev.get("criteria") or ())),
                )
                for raw_ev in (item.get("evidence") or ())
            )
            draft = ApplicationDraft(
                vacancy_id=str(item.get("vacancy_id", "")),
                resume_id=str(item.get("resume_id", "")),
                cover_letter=cover_letter,
                lint_result=lint_obj,
                cited_fact_ids=[str(fid) for fid in (item.get("cited_fact_ids") or ())],
                proactive_chat_qa=[],
                evidence=ev_list,
                letter_style=str(item.get("letter_style", "direct_tech_bullets")),
            )
            target_vacancy = vac_by_id.get(draft.vacancy_id)
            if profile is not None and target_vacancy is not None:
                draft.lint_result = self._linter.lint(cover_letter, target_vacancy, profile)
            drafts.append(draft)
        report = verify_application_package(
            vacs,
            self.policy,
            drafts=drafts,
            profile=profile,
        )
        return {
            "outcome": report.outcome.value,
            "passed": report.passed,
            "checked_items": report.checked_items,
            "advisory_ignored_for_verdict": report.advisory_ignored_for_verdict,
            "violations": [
                {
                    "code": v.code,
                    "severity": v.severity,
                    "target_id": v.target_id,
                    "message": v.message,
                    "suggested_relaxation": v.suggested_relaxation,
                    "advisory": v.advisory,
                }
                for v in report.violations
            ],
        }

    def _tool_export_sarif_audit(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        findings = self._auditor.audit(profile)
        diagnostics = []
        raw_state = args.get("by_state")
        if raw_state is not None:
            diagnostics = self._diagnostics.diagnose({str(k): int(v) for k, v in raw_state.items()})
        return build_sarif_report(profile_findings=findings, diagnostics=diagnostics, tool_version=__version__)

    def _tool_audit_system_seams(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        mono = verify_tier1_monotonicity(profile, vacs)
        profile_findings = self._auditor.audit(profile)
        resolver = EmployerGroupResolver()
        holdings = {v.vacancy_id: resolver.resolve_holding(v.employer_id, v.employer_name) for v in vacs}
        tk_signals = {
            v.vacancy_id: sigs
            for v in vacs
            if (sigs := detect_tk_rf_risk_signals(f"{v.title}\n{v.description}"))
        }
        db_ok: bool | None = None
        mismatches: list[str] = []
        if self.db_path:
            with SQLiteStateRepository(self.db_path) as repo:
                db_ok, mismatches = repo.verify_state_event_consistency()
        return {
            "version": __version__,
            "monotonicity_certified": mono.certified,
            "monotonicity_checked_pairs": mono.checked_pairs,
            "monotonicity_counterexamples": mono.counterexamples,
            "profile_finding_codes": [f.code for f in profile_findings],
            "holdings_resolved": holdings,
            "tk_rf_advisory_signals": tk_signals,
            "db_state_event_consistency_ok": db_ok,
            "db_mismatches": mismatches,
        }

    def _tool_adapt_resume_ats(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        pkg = self._resume_adapter.adapt(vacancy, profile)
        return {
            "vacancy_id": pkg.vacancy_id,
            "base_resume_id": pkg.base_resume_id,
            "target_title": pkg.target_title,
            "truth_grounded": pkg.truth_grounded,
            "ungrounded_rejected": list(pkg.ungrounded_rejected),
            "prioritized_skills": list(pkg.prioritized_skills),
            "ats_score": asdict(pkg.ats_score),
            "single_column_markdown": pkg.single_column_markdown,
        }

    def _tool_build_interview_prep(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        rf = self._red_flags.analyze(vacancy)
        pack = self._interview_prep.build_prep_pack(
            vacancy, profile, red_flag_report=rf, interview_role=str(args.get("interview_role", "technical")),
        )
        return asdict(pack)

    def _tool_parse_telegram_vacancy(self, args: dict[str, Any]) -> dict[str, Any]:
        parsed = self._tg_parser.parse_raw_post(
            str(args["raw_text"]),
            channel=str(args.get("channel", "@tg_jobs")),
        )
        rf = self._red_flags.analyze(parsed.vacancy)
        sal = parsed.vacancy.salary
        return {
            "vacancy_id": parsed.vacancy.vacancy_id,
            "employer_name": parsed.vacancy.employer_name,
            "title": parsed.vacancy.title,
            "area": parsed.vacancy.area,
            "work_format": parsed.vacancy.work_format,
            "salary": asdict(sal) if sal else None,
            "key_skills": list(parsed.vacancy.key_skills),
            "direct_contacts": list(parsed.direct_contacts),
            "parsing_warnings": list(parsed.parsing_warnings),
            "red_flags": {
                "risk_score": rf.risk_score,
                "risk_level": rf.risk_level,
                "findings": [asdict(f) for f in rf.findings],
            },
        }

    def _tool_get_kanban_board(self, args: dict[str, Any]) -> dict[str, Any]:
        _ = args
        if not self.db_path:
            return {"error": "db_path_not_configured"}
        with SQLiteStateRepository(self.db_path) as repo:
            records = repo.list_applications()
        board = self._kanban.build_board(records)
        return {
            "total_cards": board.total_cards,
            "columns": {k: [asdict(c) for c in v] for k, v in board.columns.items()},
            "reminders": [asdict(r) for r in board.reminders],
        }

    def _tool_simulate_hh_8_readers(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacancy = vacancy_from_dict(args["vacancy"])
        resume_id = args.get("resume_id")
        slot = profile.get_slot(str(resume_id)) if resume_id else None
        report = self._hh_twin.evaluate(vacancy, profile, slot=slot)
        return asdict(report)

    def _tool_analyze_career_gap(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        return asdict(analyze_career_gap(profile, vacs))

    def _tool_get_market_pulse_and_quartiles(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        days = int(args.get("days", 30))
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        records = []
        if self.db_path and Path(self.db_path).exists():
            with SQLiteStateRepository(self.db_path) as repo:
                if not vacs:
                    vacs = repo.list_vacancies(limit=100)
                records = repo.list_applications()
        target = next((s.desired_salary_rub for s in profile.resume_slots if s.desired_salary_rub), None)
        return {
            "salary_quartiles": compute_salary_quartiles(vacs, candidate_target_rub=target),
            "funnel_pulse": compute_funnel_pulse(records, days=days),
        }

    def _tool_compare_offers_and_scorecard(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        vacs = [vacancy_from_dict(v) for v in args.get("vacancies", [])]
        relocation_ready = bool(args.get("relocation_ready", False))
        return compare_offers(vacs, profile, relocation_ready=relocation_ready)

    def _tool_adapt_interview_story(self, args: dict[str, Any]) -> dict[str, Any]:
        profile = self._require_profile()
        question = str(args["question"]).strip()
        if not question:
            raise ValueError("question is required")
        raw_ids = args.get("fact_ids")
        fact_ids = (
            [str(x) for x in raw_ids if str(x).strip()]
            if isinstance(raw_ids, list)
            else []
        )
        require_verified = bool(args.get("require_verified", False))
        bank = StoryBank()
        if not fact_ids:
            if not profile.evidence_facts:
                raise ValueError("NO_EVIDENCE_FACTS")
            fact_ids = [profile.evidence_facts[0].fact_id]
        story = bank.add_story(
            profile,
            fact_ids,
            reflection=str(args.get("reflection") or ""),
            require_verified=require_verified,
        )
        return bank.adapt_story(story, question, profile)

    def _tool_plan_followup_schedule(self, args: dict[str, Any]) -> dict[str, Any]:
        vid = str(args.get("vacancy_id") or "vac_followup").strip()
        rec: ApplicationRecord | None = None
        if self.db_path and Path(self.db_path).exists() and args.get("vacancy_id"):
            with SQLiteStateRepository(self.db_path) as repo:
                rec = repo.get_application(vid)
        if rec is None:
            state = ApplicationState(str(args.get("state") or ApplicationState.SUBMITTED.value))
            sub_dt = parse_iso_dt(args.get("submitted_at"))
            upd_dt = parse_iso_dt(args.get("updated_at"))
            if upd_dt is not None:
                rec = ApplicationRecord(
                    vacancy_id=vid,
                    employer_id="emp_mcp",
                    state=state,
                    submitted_at=sub_dt,
                    updated_at=upd_dt,
                )
            else:
                rec = ApplicationRecord(
                    vacancy_id=vid,
                    employer_id="emp_mcp",
                    state=state,
                    submitted_at=sub_dt,
                )
        ref_now = parse_iso_dt(args.get("now"))
        stage_override = str(args["stage_override"]) if args.get("stage_override") else None
        actions = FollowupCadence().compute_followup_schedule(rec, now=ref_now, stage_override=stage_override)
        return {
            "vacancy_id": rec.vacancy_id,
            "state": rec.state.value,
            "actions": [a.to_dict() for a in actions],
            "draft_only": True,
            "auto_send": False,
        }

    def _tool_analyze_contract_clauses(self, args: dict[str, Any]) -> dict[str, Any]:
        text = str(args.get("contract_text") or "").strip()
        if not text:
            raise ValueError("contract_text is required")
        companion = ContractCompanion()
        clauses = companion.read_contract(text)
        pack = companion.generate_lawyer_questions(clauses)
        return {"clauses": [c.to_dict() for c in clauses], **pack}

    def _tool_compute_salary_gap(self, args: dict[str, Any]) -> dict[str, Any]:
        adv_raw = args.get("advertised_amount")
        comp_raw = args.get("competing_amount")
        report = SalaryGapAnalyzer().analyze(
            desired=args["desired_net_rub"],
            advertised=adv_raw,
            offered=args["offered_amount"],
            currency=str(args.get("currency") or "RUR"),
            gross=bool(args.get("gross", False)),
            same_market=bool(args.get("same_market", True)),
            competing_offer=comp_raw,
        )
        return report.to_dict()


def read_jsonrpc_message(stream: BinaryIO) -> tuple[dict[str, Any], bool] | None:
    incoming = read_frame(stream)
    if incoming is None:
        return None
    message, framed = incoming
    if not isinstance(message, dict):
        raise ValueError("JSON-RPC message must be an object")
    return message, framed


def write_jsonrpc_message(
    stream: BinaryIO,
    payload: Mapping[str, Any],
    *,
    framed: bool,
) -> None:
    """Пишет ответ JSON-RPC в том же framing-формате, что прислал клиент."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header)
        stream.write(encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def build_registry_from_env(
    *,
    policy_path: str | None = None,
    profile_path: str | None = None,
    db_path: str | None = None,
    tool_profile: str = "full",
) -> MCPToolRegistry:
    """Собирает `MCPToolRegistry` из явных путей или переменных окружения."""
    eff_policy = policy_path or os.environ.get("HH_AGENT_POLICY") or "config/config.example.toml"
    eff_profile = profile_path or os.environ.get("HH_AGENT_PROFILE") or "data/fixtures/candidate_profile.example.json"
    eff_db = db_path if db_path is not None else os.environ.get("HH_AGENT_DB")
    policy = load_policy(eff_policy) if eff_policy and Path(eff_policy).exists() else ApplicationPolicy()
    profile = load_candidate_profile(eff_profile) if eff_profile and Path(eff_profile).exists() else None
    return MCPToolRegistry(policy=policy, profile=profile, db_path=eff_db, tool_profile=tool_profile)


def main_cli(argv: list[str] | None = None) -> int:
    """Выделенная точка входа `hh-agent-mcp` (stdio и Streamable HTTP)."""
    parser = argparse.ArgumentParser(prog="hh-agent-mcp", description="hh-agent MCP server (stdio / Streamable HTTP)")
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    parser.add_argument("--allowed-origin", action="append", default=[])
    parser.add_argument("--allowed-host", action="append", default=[])
    parser.add_argument("--policy")
    parser.add_argument("--profile")
    parser.add_argument("--db")
    parser.add_argument("--tool-profile", choices=tuple(TOOL_PROFILES), default="full")
    args = parser.parse_args(argv)

    registry = build_registry_from_env(
        tool_profile=args.tool_profile,
        policy_path=args.policy,
        profile_path=args.profile,
        db_path=args.db,
    )
    if args.transport == "stdio":
        registry.serve_stdio_binary()
        return 0

    from .mcp_http import serve_mcp_http

    token = os.environ.get(args.auth_token_env) or None
    serve_mcp_http(
        registry,
        host=args.host,
        port=args.port,
        auth_token=token,
        allowed_origins=tuple(args.allowed_origin),
        allowed_hosts=tuple(args.allowed_host),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
