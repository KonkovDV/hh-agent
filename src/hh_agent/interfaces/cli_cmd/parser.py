"""Построитель аргументов командной строки hh-agent."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from hh_agent import __version__
from hh_agent.application.career_os import CareerLifecycleMode
from hh_agent.application.precision_strategy import SearchRegime
from hh_agent.domain.models import ExecutionMode

from ..mcp_server import TOOL_PROFILES
from .cmd_eval import (
    _cmd_attest_bundle,
    _cmd_audit_merkle,
    _cmd_bandit_status,
    _cmd_blind_eval_evaluate,
    _cmd_blind_eval_export,
    _cmd_blind_eval_reconcile,
    _cmd_diagnose_funnel,
    _cmd_eval_sandbox,
    _cmd_export_oversight_log,
    _cmd_export_sarif,
    _cmd_notary_check,
    _cmd_plan_day,
    _cmd_rank_rrf,
    _cmd_recourse,
    _cmd_screening_gaps,
    _cmd_search_lab,
    _cmd_verify_consistency,
)
from .cmd_ops import (
    _cmd_a2a_handshake,
    _cmd_agent_card,
    _cmd_approve,
    _cmd_autopilot,
    _cmd_bot_telegram,
    _cmd_career_gap,
    _cmd_career_os,
    _cmd_chat_draft,
    _cmd_clarify,
    _cmd_cloud_agent_config,
    _cmd_confirm_sent,
    _cmd_connect_agents,
    _cmd_demo,
    _cmd_export_csv,
    _cmd_hh_oauth_status,
    _cmd_hh_oauth_url,
    _cmd_history,
    _cmd_mcp_bridge,
    _cmd_mcp_config,
    _cmd_mcp_serve,
    _cmd_mcp_tools,
    _cmd_prompt_preview,
    _cmd_purge,
    _cmd_queue,
    _cmd_recheck,
    _cmd_redraft,
    _cmd_review_draft,
    _cmd_revoke,
    _cmd_run,
    _cmd_serve,
    _cmd_stats,
    _cmd_verify_audit,
)
from .cmd_profile import (
    _cmd_adapt_resume,
    _cmd_backup,
    _cmd_check_profile,
    _cmd_coach_facts,
    _cmd_export_bundle,
    _cmd_followup,
    _cmd_ghost_jobs,
    _cmd_hh_twin,
    _cmd_import_career_feed,
    _cmd_import_credentials,
    _cmd_import_resume,
    _cmd_init,
    _cmd_merge_resumes,
    _cmd_offer,
    _cmd_profile_snapshots,
    _cmd_readiness,
    _cmd_reply,
    _cmd_restore,
    _cmd_rollback_profile,
    _cmd_story_bank,
    _cmd_verify_ats,
    _cmd_verify_backup,
    _cmd_verify_entitlement,
)
from .common import (
    DEFAULT_DB_PATH,
    DEFAULT_DEMO_DB_PATH,
    DEFAULT_POLICY_PATH,
    DEFAULT_PROFILE_PATH,
    FIXTURE_TIME,
    LOCAL_POLICY_PATH,
    LOCAL_PROFILE_PATH,
)


def build_parser() -> argparse.ArgumentParser:
    from .. import cli as _cli

    parser = argparse.ArgumentParser(prog="hh-agent", description="Подбор вакансий, подготовка резюме и учёт откликов")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Проверить конфигурацию (JSON/TOML), окружение и guard-флаги")
    p_doc.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_doc.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_doc.add_argument("--db", default=DEFAULT_DB_PATH)
    p_doc.add_argument("--live", action="store_true", help="Дополнительно проверить api.hh.ru и Telegram getMe")
    p_doc.set_defaults(func=_cli._cmd_doctor)

    p_demo = sub.add_parser("demo", help="Запустить полный цикл на фикстурах")
    p_demo.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_demo.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_demo.add_argument("--vacancies", default="data/fixtures/sample_vacancies.json")
    p_demo.add_argument("--mode", choices=[m.value for m in ExecutionMode])
    p_demo.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_demo.add_argument("--review-dir", default="outputs/review_queue")
    p_demo.add_argument("--now", default=FIXTURE_TIME)
    p_demo.set_defaults(func=_cmd_demo)

    p_queue = sub.add_parser("queue", help="Показать ручную очередь (has_test, response_url, CAPTCHA)")
    p_queue.add_argument("--db", default="outputs/demo.db")
    p_queue.add_argument("--mark-viewed", help="Пометить вакансию просмотренной")
    p_queue.set_defaults(func=_cmd_queue)

    recheck = sub.add_parser("recheck", help="Уточнить профиль или выбрать требование для повторного разбора")
    recheck.add_argument("--vacancy-id", required=True)
    recheck.add_argument("--profile", required=True)
    recheck.add_argument("--db", required=True)
    recheck.add_argument("--policy", default="config/config.example.toml")
    recheck.add_argument("--review-dir", default="outputs/review_queue")
    recheck.add_argument("--requirement", default="")
    recheck.set_defaults(func=_cmd_recheck)

    p_run = sub.add_parser("run", help="Запустить цикл CycleRunner под instance_lock")
    p_run.add_argument("--policy")
    p_run.add_argument("--profile")
    p_run.add_argument("--vacancies", default="data/fixtures/sample_vacancies.json")
    p_run.add_argument("--mode", choices=[m.value for m in ExecutionMode])
    source = p_run.add_mutually_exclusive_group()
    source.add_argument("--fixture", action="store_true", help="Прочитать вакансии из файла без пауз")
    source.add_argument("--live", action="store_true", help="Запросить вакансии через api.hh.ru при наличии доступа")
    p_run.add_argument("--query", default="Python FastAPI")
    p_run.add_argument("--area", default="1")
    p_run.add_argument("--per-page", type=int, default=12)
    p_run.add_argument("--hydrate", type=int, default=5)
    p_run.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"))
    p_run.add_argument("--telegram", action="store_true", help="Отправлять уведомления через TelegramNotifier")
    p_run.add_argument("--db", default="outputs/run.db")
    p_run.add_argument("--review-dir", default="outputs/review_queue")
    p_run.add_argument("--lock-file", default="outputs/.hh-agent.lock")
    p_run.add_argument("--interval-sec", type=float, default=300.0)
    p_run.add_argument("--max-cycles", type=int, default=1)
    p_run.add_argument("--now")
    p_run.set_defaults(func=_cmd_run)

    p_check = sub.add_parser("check-profile", help="Аудит Единого профиля hh.ru")
    p_check.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_check.add_argument("--now")
    p_check.set_defaults(func=_cmd_check_profile)

    p_eval = sub.add_parser("eval-sandbox", help="Сравнение конфигураций в оффлайн-песочнице")
    p_eval.add_argument("--dataset", default="data/fixtures/sandbox_dataset.json")
    p_eval.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_eval.add_argument("--k", type=int, default=5)
    p_eval.add_argument("--min-criteria-for-reorder", type=int, default=None)
    p_eval.add_argument("--selective", action="store_true",
                        help="Включить детерминированный селективный каскад (t_dom=0.25, min_criteria=5, гибрид 0.5/0.5)")
    output_mode = p_eval.add_mutually_exclusive_group()
    output_mode.add_argument("--explain", action="store_true", help="Сравнить этапы отбора и влияние равных баллов")
    output_mode.add_argument("--sweep-criteria", action="store_true",
                             help="JSON с результатами для всех точек смены порога на одних и тех же оценках")
    output_mode.add_argument("--holdout", action="store_true",
                             help="Однократный JSON-прогон пре-регистрированного селективного каскада на независимом holdout")
    p_eval.add_argument("--now", default=FIXTURE_TIME)
    p_eval.set_defaults(func=_cmd_eval_sandbox)

    p_chat = sub.add_parser("chat-draft", help="Черновик ответа для ИИ-чата работодателя hh.ru")
    p_chat.add_argument("--question", required=True)
    p_chat.add_argument("--vacancy-id", default="vac_chat")
    p_chat.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_chat.add_argument("--db", help="SQLite БД для базы разъяснений (Svod loop)")
    p_chat.set_defaults(func=_cmd_chat_draft)

    history = sub.add_parser("history", help="Последние изменения вакансии и оценки профиля")
    history.add_argument("--db", required=True)
    history.add_argument("--vacancy-id", required=True)
    history.set_defaults(func=_cmd_history)

    p_stats = sub.add_parser("stats", help="Статистика воронки из SQLite БД")
    p_stats.add_argument("--db", default="outputs/demo.db")
    p_stats.set_defaults(func=_cmd_stats)

    p_review = sub.add_parser("review-draft", help="Показать письмо, источники, пробелы и версию черновика")
    p_review.add_argument("--vacancy-id", required=True)
    p_review.add_argument("--db", default=DEFAULT_DB_PATH)
    p_review.add_argument("--profile", help="Сверить использованные факты с указанным профилем")
    p_review.set_defaults(func=_cmd_review_draft)

    p_approve = sub.add_parser("approve", help="Одобрить черновик без отметки об отправке")
    p_approve.add_argument("--vacancy-id", required=True)
    p_approve.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_approve.add_argument("--db", default=DEFAULT_DB_PATH)
    p_approve.add_argument("--review-dir", default="outputs/review_queue")
    p_approve.add_argument("--approve-only", action="store_true", help=argparse.SUPPRESS)
    p_approve.add_argument("--profile", help="Сверить использованные факты с указанным профилем")
    p_approve.add_argument("--revision", help="Версия из review-draft для защиты от одобрения изменённого письма")
    p_approve.set_defaults(func=_cmd_approve)

    revoke = sub.add_parser("revoke-approval", help="Отозвать одобрение до ручной отправки")
    revoke.add_argument("--db", default=DEFAULT_DB_PATH)
    revoke.add_argument("--vacancy-id", required=True)
    revoke.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    revoke.add_argument("--review-dir", default="outputs/review_queue")
    revoke.add_argument("--approval-revision", required=True, help="Поле approval_revision из review-draft")
    revoke.set_defaults(func=_cmd_revoke)

    p_conf = sub.add_parser("confirm-sent", help="Шаг 2 двухфазного HITL: подтвердить ручную отправку (APPROVED -> SUBMITTED)")
    p_conf.add_argument("--vacancy-id", required=True)
    p_conf.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_conf.add_argument("--db", default=DEFAULT_DB_PATH)
    p_conf.add_argument("--review-dir", default="outputs/review_queue")
    p_conf.add_argument("--approval-revision", help="Версия одобрения из review-draft")
    p_conf.set_defaults(func=_cmd_confirm_sent)

    p_rd = sub.add_parser("redraft", help="Перегенерировать черновик и карточку ревью для AWAITING_APPROVAL")
    rd_grp = p_rd.add_mutually_exclusive_group(required=True)
    rd_grp.add_argument("--vacancy-id")
    rd_grp.add_argument("--all", action="store_true")
    p_rd.add_argument("--policy", default="config/config.example.toml")
    p_rd.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rd.add_argument("--reselect-slot", action="store_true", help="Заново выбрать резюме после смены профиля")
    p_rd.add_argument("--db", default="outputs/hh_agent.db")
    p_rd.add_argument("--review-dir", default="outputs/review_queue")
    p_rd.set_defaults(func=_cmd_redraft)

    p_mcp = sub.add_parser("mcp-tools", help="Показать JSON-манифест MCP-инструментов")
    p_mcp.add_argument("--tool-profile", choices=TOOL_PROFILES, default="full")
    p_mcp.set_defaults(func=_cmd_mcp_tools)

    p_va = sub.add_parser("verify-audit", help="Проверить SHA-256 хэш-цепочку state_events")
    p_va.add_argument("--db", default="outputs/demo.db")
    p_va.set_defaults(func=_cmd_verify_audit)

    p_purge = sub.add_parser("purge", help="Очистить устаревшие raw_json/cover_letter (152-ФЗ ст. 5 ч. 7)")
    p_purge.add_argument("--db", default="outputs/demo.db")
    p_purge.add_argument("--retention-days", type=int, default=14)
    p_purge.set_defaults(func=_cmd_purge)

    p_csv = sub.add_parser("export-csv", help="Экспортировать воронку в безопасный CSV (OWASP CSV injection guard)")
    p_csv.add_argument("--db", default="outputs/demo.db")
    p_csv.add_argument("--out", default="outputs/funnel.csv")
    p_csv.set_defaults(func=_cmd_export_csv)

    p_ms = sub.add_parser("mcp-serve", help="Запустить JSON-RPC 2.0 MCP-сервер (stdio или Streamable HTTP)")
    p_ms.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    p_ms.add_argument("--host", default="127.0.0.1")
    p_ms.add_argument("--port", type=int, default=8765)
    p_ms.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_ms.add_argument("--allowed-origin", action="append", default=[])
    p_ms.add_argument("--allowed-host", action="append", default=[])
    p_ms.add_argument("--policy")
    p_ms.add_argument("--profile")
    p_ms.add_argument("--db")
    p_ms.add_argument("--tool-profile", choices=tuple(TOOL_PROFILES), default="full")
    p_ms.set_defaults(func=_cmd_mcp_serve)

    p_mc = sub.add_parser("mcp-config", help="Сгенерировать готовый конфиг подключения MCP-клиента")
    p_mc.add_argument(
        "--client",
        choices=("claude-desktop", "cursor", "vscode", "antigravity", "antigravity-live", "codex", "codex-live", "http"),
        required=True,
    )
    p_mc.add_argument("--policy", default="config/config.example.toml")
    p_mc.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_mc.add_argument("--db", default="outputs/demo.db")
    p_mc.add_argument("--host", default="127.0.0.1")
    p_mc.add_argument("--port", type=int, default=8765)
    p_mc.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_mc.add_argument("--env-file", default=".env")
    p_mc.add_argument("--out")
    p_mc.set_defaults(func=_cmd_mcp_config)

    p_mb = sub.add_parser("mcp-bridge", help="Stdio <-> Streamable HTTP мост к живому hh-agent /mcp (без секретов в конфиге)")
    p_mb.add_argument("--url", default=os.environ.get("HH_AGENT_MCP_URL", "http://127.0.0.1:8787/mcp"))
    p_mb.add_argument("--env-file", default=os.environ.get("HH_AGENT_ENV_FILE", ".env"))
    p_mb.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_mb.add_argument("--prefer-env", action="store_true", help="Приоритет переменной окружения над .env для ротации токена")
    p_mb.set_defaults(func=_cmd_mcp_bridge)

    p_osint = sub.add_parser("osint", help="OSINT-досье работодателя по соседним вакансиям и ИНН ФНС")
    p_osint.add_argument("--employer-id", required=True)
    p_osint.add_argument("--vacancy-id")
    p_osint.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_osint.add_argument("--inn")
    p_osint.add_argument("--now", default=FIXTURE_TIME)
    p_osint.set_defaults(func=_cli._cmd_osint)

    p_rrf = sub.add_parser("rank-rrf", help="Приоритизация вакансий через BM25 + 4-сигнальный RRF")
    p_rrf.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_rrf.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_rrf.add_argument("--now", default=FIXTURE_TIME)
    p_rrf.set_defaults(func=_cmd_rank_rrf)

    p_card = sub.add_parser("agent-card", help="Экспорт zero-PII 2027 A2A Agent Card + W3C VC 2.0")
    p_card.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_card.add_argument("--policy", default="config/config.example.toml")
    p_card.add_argument("--signing-seed-file", help="Локальный файл с 32 байтами seed Ed25519 только для карточки")
    p_card.set_defaults(func=_cmd_agent_card)

    p_bandit = sub.add_parser("bandit-status", help="Показать или инициализировать руки Thompson Sampling")
    p_bandit.add_argument("--db", default="outputs/demo.db")
    p_bandit.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_bandit.set_defaults(func=_cmd_bandit_status)

    lab = sub.add_parser("search-lab", help="Сравнить узкий и расширенный поиск на локальных данных")
    lab.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    lab.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    lab.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    lab.add_argument("--now", default=FIXTURE_TIME)
    lab.add_argument("--k", type=int, default=5)
    lab.add_argument("--budget", type=int, default=20)
    lab.set_defaults(func=_cmd_search_lab)

    p_plan = sub.add_parser("plan-day", help="Сформировать суточный precision-first портфель откликов")
    p_plan.add_argument("--regime", choices=[r.value for r in SearchRegime], default=SearchRegime.CORE_PRECISION.value)
    p_plan.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_plan.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_plan.add_argument("--active-interviews", type=int, default=0)
    p_plan.add_argument("--pending-reviews", type=int, default=0)
    p_plan.add_argument("--now", default=FIXTURE_TIME)
    p_plan.set_defaults(func=_cmd_plan_day)

    p_sim = sub.add_parser("simulate-strategy", help="Сравнить стратегии (blind 200 vs precision 18 vs sniper 3)")
    p_sim.add_argument("--days", type=int, default=60)
    p_sim.add_argument("--supply", type=int, default=18)
    p_sim.add_argument("--base-top-p", type=float, default=0.14)
    p_sim.set_defaults(func=_cli._cmd_simulate_strategy)

    p_diag = sub.add_parser("diagnose-funnel", help="Диагностика утечек воронки по 8 читателям hh.ru")
    p_diag.add_argument("--db", default="outputs/demo.db")
    p_diag.add_argument("--chat-sla-min", type=float, default=None)
    p_diag.set_defaults(func=_cmd_diagnose_funnel)

    p_merkle = sub.add_parser("audit-merkle", help="Корень дерева Меркла RFC 6962 и proof включения")
    p_merkle.add_argument("--db", default="outputs/demo.db")
    p_merkle.add_argument("--event-id", type=int)
    p_merkle.set_defaults(func=_cmd_audit_merkle)

    p_rec = sub.add_parser("recourse", help="Поиск оптимального пути к целевому Tier1-скору (mutable-only)")
    p_rec.add_argument("--vacancy-id", required=True)
    p_rec.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_rec.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_rec.add_argument("--target-score", type=float, default=0.75)
    p_rec.add_argument("--now", default=FIXTURE_TIME)
    p_rec.set_defaults(func=_cmd_recourse)

    p_not = sub.add_parser("notary-check", help="Независимая fail-closed проверка пакета (Notary)")
    p_not.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_not.add_argument("--policy", default="config/config.example.toml")
    p_not.add_argument("--now", default=FIXTURE_TIME)
    p_not.set_defaults(func=_cmd_notary_check)

    p_sarif = sub.add_parser("export-sarif", help="Экспорт OASIS SARIF 2.1.0 отчёта")
    p_sarif.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_sarif.add_argument("--db", default="outputs/demo.db")
    p_sarif.add_argument("--out", default="outputs/audit.sarif.json")
    p_sarif.set_defaults(func=_cmd_export_sarif)

    p_att = sub.add_parser("attest-bundle", help="Выпуск квитанции целостности in-toto Statement v1")
    p_att.add_argument("--dir", required=True)
    p_att.add_argument("--db")
    p_att.add_argument("--run-id", default="local-run")
    p_att.add_argument("--out", default="outputs/attestation.intoto.json")
    p_att.set_defaults(func=_cmd_attest_bundle)

    p_clr = sub.add_parser("clarify", help="Сохранить разъяснение кандидата для чата (Svod loop)")
    p_clr.add_argument("--db", default="outputs/demo.db")
    p_clr.add_argument("--question", required=True)
    p_clr.add_argument("--answer", required=True)
    p_clr.set_defaults(func=_cmd_clarify)

    p_vc = sub.add_parser("verify-consistency", help="Кросс-табличная проверка applications == state_events + Merkle")
    p_vc.add_argument("--db", default="outputs/demo.db")
    p_vc.set_defaults(func=_cmd_verify_consistency)

    p_seams = sub.add_parser("audit-seams", help="5-линзовый самоаудит швов системы (монотонность, БД, профиль, шардинг, ТК РФ)")
    p_seams.add_argument("--db", default="outputs/demo.db")
    p_seams.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_seams.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_seams.add_argument("--sharding-total", type=int, default=4500)
    p_seams.add_argument("--now", default=FIXTURE_TIME)
    p_seams.set_defaults(func=_cli._cmd_audit_seams)

    p_adapt = sub.add_parser("adapt-resume", help="Zero-fabrication адаптация резюме под ATS и оценка /10 («К Собесу!»)")
    p_adapt.add_argument("--vacancy-id", required=True)
    p_adapt.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_adapt.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_adapt.add_argument("--out-html")
    p_adapt.add_argument("--out-tex")
    p_adapt.add_argument("--out-json-resume")
    p_adapt.add_argument("--out-docx")
    p_adapt.add_argument("--contact-scope", help="Подмножество каналов: email,telegram,phone,github")
    p_adapt.add_argument("--now", default=FIXTURE_TIME)
    p_adapt.set_defaults(func=_cmd_adapt_resume)

    p_snaps = sub.add_parser("profile-snapshots", help="Показать версионные снимки локального профиля (без ПДн)")
    p_snaps.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_snaps.set_defaults(func=_cmd_profile_snapshots)

    p_rb = sub.add_parser("rollback-profile", help="Восстановить локальный профиль из сохранённого снимка")
    p_rb.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rb.add_argument("--snapshot-id", required=True)
    p_rb.set_defaults(func=_cmd_rollback_profile)

    p_bk = sub.add_parser("backup", help="Создать проверенный WAL-safe ZIP бэкап базы SQLite и профиля")
    p_bk.add_argument("--db", default=DEFAULT_DB_PATH)
    p_bk.add_argument("--profile", help="Профиль JSON, по умолчанию локальный при наличии")
    p_bk.add_argument("--out", default="outputs/hh_agent_backup.zip")
    p_bk.set_defaults(func=_cmd_backup)

    p_verify_backup = sub.add_parser("verify-backup", help="Проверить ZIP пробным восстановлением во временную папку")
    p_verify_backup.add_argument("--file", required=True)
    p_verify_backup.set_defaults(func=_cmd_verify_backup)

    p_rs = sub.add_parser("restore", help="Проверить ZIP и восстановить базу и профиль в новые файлы")
    p_rs.add_argument("--file", required=True)
    p_rs.add_argument("--db", default=DEFAULT_DB_PATH)
    p_rs.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_rs.set_defaults(func=_cmd_restore)

    p_bnd = sub.add_parser("export-bundle", help="Выгрузить синхронизированный пакет отклика (DOCX+HTML+JSON+письмо+manifest)")
    p_bnd.add_argument("--vacancy-id", required=True)
    p_bnd.add_argument("--db", default=DEFAULT_DB_PATH)
    p_bnd.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_bnd.add_argument("--contact-scope", help="Подмножество каналов: email,telegram,phone,github")
    p_bnd.add_argument("--out", default="outputs/application_bundle.zip")
    p_bnd.set_defaults(func=_cmd_export_bundle)

    p_rdy = sub.add_parser("readiness", help="Единая Go/No-Go проверка готовности контура к запуску (Zero-PII JSON)")
    p_rdy.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_rdy.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_rdy.add_argument("--db", default=DEFAULT_DB_PATH)
    p_rdy.set_defaults(func=_cmd_readiness)

    p_prep = sub.add_parser("prep-interview", help="Пакет подготовки к собеседованию: Topic Map, STAR, мок-вопросы, ЗП («Предсобес»)")
    p_prep.add_argument("--vacancy-id", required=True)
    p_prep.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_prep.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_prep.add_argument("--interview-role", choices=["technical", "manager", "hr", "ai"], default="technical")
    p_prep.add_argument("--out")
    p_prep.add_argument("--now", default=FIXTURE_TIME)
    p_prep.set_defaults(func=_cli._cmd_prep_interview)

    p_tg = sub.add_parser("parse-tg", help="Парсинг вакансии из Telegram-поста + 9-факторный Red-Flag анализ")
    tg_grp = p_tg.add_mutually_exclusive_group(required=True)
    tg_grp.add_argument("--text")
    tg_grp.add_argument("--file")
    p_tg.add_argument("--channel", default="@tg_jobs")
    p_tg.set_defaults(func=_cli._cmd_parse_tg)

    p_kb = sub.add_parser("kanban", help="Канбан-трекер откликов и SLA-напоминания («Сопровод» + JobRemind)")
    p_kb.add_argument("--db", default="outputs/demo.db")
    p_kb.add_argument("--out-html")
    p_kb.add_argument("--now")
    p_kb.set_defaults(func=_cli._cmd_kanban)

    p_twin = sub.add_parser("hh-twin", help="Цифровой двойник 8 читателей hh.ru и обратный Deep Search (v1.6.0)")
    p_twin.add_argument("--vacancy-id", required=True)
    p_twin.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_twin.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_twin.add_argument("--resume-id")
    p_twin.add_argument("--out")
    p_twin.add_argument("--now", default=FIXTURE_TIME)
    p_twin.set_defaults(func=_cmd_hh_twin)

    p_init = sub.add_parser("init", help="Инициализировать локальное рабочее окружение (.env, config.local.toml, data/private/)")
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_imp = sub.add_parser("import-resume", help="Импорт резюме из JSON hh.ru, DOCX, Markdown или TXT")
    p_imp.add_argument("--file", required=True)
    p_imp.add_argument("--out", default="data/private/candidate_profile.json")
    p_imp.add_argument("--candidate-id", default="cand_local_001")
    import_action = p_imp.add_mutually_exclusive_group()
    import_action.add_argument("--preview", action="store_true", help="Сравнить с профилем --out без записи")
    import_action.add_argument("--confirm", metavar="REVISION", help="Подтвердить просмотренную замену профиля")
    import_action.add_argument("--compare-with", metavar="FILE", help="Сравнить два исходных резюме без записи")
    p_imp.set_defaults(func=_cmd_import_resume)

    p_sync = sub.add_parser(
        "sync-live",
        help="[DEPRECATED с 2027-02-08] Разовая синхронизация с api.hh.ru (альтернативы: VacancyInbox, import-career-feed)",
    )
    p_sync.add_argument("--query", required=True)
    p_sync.add_argument("--area", default="1")
    p_sync.add_argument("--per-page", type=int, default=20)
    p_sync.add_argument("--hydrate", type=int, default=8)
    p_sync.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_sync.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_sync.add_argument("--db", default="outputs/hh_agent.db")
    p_sync.add_argument("--review-dir", default="outputs/review_queue")
    p_sync.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_sync.set_defaults(func=_cli._cmd_sync_live)

    p_srv = sub.add_parser("serve", help="Запустить локальный Web Control Center (+ опционально совмещённый MCP)")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8787)
    p_srv.add_argument("--policy", default=os.environ.get("HH_AGENT_POLICY") or DEFAULT_POLICY_PATH)
    p_srv.add_argument("--profile", default=os.environ.get("HH_AGENT_PROFILE"))
    p_srv.add_argument("--fallback-profile")
    p_srv.add_argument("--db", default=os.environ.get("HH_AGENT_DB") or DEFAULT_DB_PATH)
    p_srv.add_argument("--review-dir", default="outputs/review_queue")
    p_srv.add_argument("--with-mcp", action="store_true")
    p_srv.add_argument("--auth-token-env", default="HH_AGENT_MCP_TOKEN")
    p_srv.add_argument("--allowed-origin", action="append", default=[])
    p_srv.add_argument("--allowed-host", action="append", default=[])
    p_srv.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_srv.add_argument("--open-browser", action="store_true")
    inbox = p_srv.add_mutually_exclusive_group()
    inbox.add_argument(
        "--inbox-dir", type=Path, help="Локальная папка вакансий для разбора без API и отправки",
        default=Path("data/private/vacancies") if os.environ.get("HH_AGENT_INBOX_ENABLED", "").lower() in {"true", "1"} else None,
    )
    inbox.add_argument("--no-inbox", dest="inbox_dir", action="store_const", const=None, help="Отключить импорт из папки")
    p_srv.add_argument("--daily-backup-dir", type=Path, default=os.getenv("HH_AGENT_DAILY_BACKUP_DIR") or None,
                       help="Отдельная папка для семи ежедневных копий")
    p_srv.add_argument("--tool-profile", choices=tuple(TOOL_PROFILES), default="full")
    p_srv.set_defaults(func=_cmd_serve)

    p_bot = sub.add_parser("bot-telegram", help="Запустить интерактивный Telegram HITL-бот (команды + пересылка постов)")
    p_bot.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_bot.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_bot.add_argument("--db", default="outputs/hh_agent.db")
    p_bot.add_argument("--review-dir", default="outputs/review_queue")
    p_bot.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_bot.add_argument("--poll-interval", type=float, default=2.0)
    p_bot.set_defaults(func=_cmd_bot_telegram)

    p_gap = sub.add_parser("career-gap", help="Направленный граф навыков: единственный навык, открывающий максимум вакансий")
    p_gap.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_gap.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_gap.add_argument("--db")
    p_gap.add_argument(
        "--demand-weights",
        action="store_true",
        help="Применить эвристические веса агентского спроса (mcp, a2a, rag, llm-agents, orchestration)",
    )
    p_gap.set_defaults(func=_cmd_career_gap)

    p_mp = sub.add_parser("market-pulse", help="Рыночные квартили ЗП (net RUB, календарный МРОТ (28 935 ₽ с 01.01.2027, 357-ФЗ, 27 093 ₽ в 2026 году), fork_span) и пульс воронки")
    p_mp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_mp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_mp.add_argument("--db")
    p_mp.add_argument("--days", type=int, default=30)
    p_mp.set_defaults(func=_cli._cmd_market_pulse)

    p_cmp = sub.add_parser("compare-offers", help="6-мерный A–F scorecard и сравнение вакансий с neighbor_edge")
    p_cmp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cmp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_cmp.add_argument("--relocation-ready", action="store_true")
    p_cmp.add_argument("--now", default=FIXTURE_TIME)
    p_cmp.set_defaults(func=_cli._cmd_compare_offers)

    p_pp = sub.add_parser("prompt-preview", help="Предпросмотр очищенного текста model_text перед вызовом внешней LLM (152-ФЗ)")
    pp_grp = p_pp.add_mutually_exclusive_group(required=True)
    pp_grp.add_argument("--text")
    pp_grp.add_argument("--file")
    p_pp.add_argument("--profile", default="data/fixtures/candidate_profile.example.json")
    p_pp.set_defaults(func=_cmd_prompt_preview)

    p_exp = sub.add_parser("express", help="Единый 1-проходный экспресс-разбор вакансии (скор, ИИ hh, ATS, флаги, письмо)")
    exp_grp = p_exp.add_mutually_exclusive_group(required=True)
    exp_grp.add_argument("--vacancy-id", help="ID вакансии из файла --vacancies")
    exp_grp.add_argument("--vacancy-file", help="Путь к текстовому файлу с описанием вакансии")
    p_exp.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_exp.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_exp.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_exp.add_argument("--resume-id")
    p_exp.add_argument("--compact", action="store_true", help="Краткая сводка без полного текста письма и подробных отчётов")
    p_exp.add_argument("--now", default=FIXTURE_TIME)
    p_exp.set_defaults(func=_cli._cmd_express)

    p_cvh = sub.add_parser(
        "check-vacancy-html",
        help="Проверить открытость HTML-страницы hh.ru по schema.org/JobPosting validThrough (код 4 = закрыта)",
    )
    p_cvh.add_argument("--file", required=True, help="Путь к сохранённому HTML вакансии hh.ru")
    p_cvh.add_argument("--now")
    p_cvh.set_defaults(func=_cli._cmd_check_vacancy_html)

    p_ca = sub.add_parser("connect-agents", help="Автоподключение Antigravity и Codex CLI к живому MCP в 1 шаг")
    p_ca.add_argument("--client", choices=("all", "codex", "antigravity"), default="all",
                      help="Настроить только выбранный клиент. По умолчанию проверяются оба.")
    p_ca.add_argument("--url", default=os.environ.get("HH_AGENT_MCP_URL", "http://127.0.0.1:8787/mcp"))
    p_ca.add_argument("--env-file", default=os.environ.get("HH_AGENT_ENV_FILE", ".env"))
    p_ca.add_argument("--antigravity-config")
    p_ca.add_argument("--codex-config")
    p_ca.add_argument("--dry-run", action="store_true")
    p_ca.add_argument("--no-probe", action="store_true")
    p_ca.set_defaults(func=_cmd_connect_agents)

    p_os = sub.add_parser("hh-oauth-status", help="Статус подключения официального OAuth 2.0 hh.ru (без секретов)")
    p_os.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_os.set_defaults(func=_cmd_hh_oauth_status)

    p_ou = sub.add_parser("hh-oauth-url", help="Сгенерировать официальную ссылку авторизации OAuth 2.0 hh.ru")
    p_ou.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_ou.set_defaults(func=_cmd_hh_oauth_url)

    p_ap = sub.add_parser("autopilot", help="Автономный цикл поиска, оценки и подготовки откликов по официальному API hh.ru")
    p_ap.add_argument("--query", action="append", default=[])
    p_ap.add_argument("--area", default="1")
    p_ap.add_argument("--per-page", type=int, default=10)
    p_ap.add_argument("--hydrate", type=int, default=5)
    p_ap.add_argument("--interval-min", type=int, default=60)
    p_ap.add_argument("--once", action="store_true")
    p_ap.add_argument("--max-cycles", type=int)
    p_ap.add_argument("--policy", default=LOCAL_POLICY_PATH)
    p_ap.add_argument("--profile", default=LOCAL_PROFILE_PATH)
    p_ap.add_argument("--db", default="outputs/hh_agent.db")
    p_ap.add_argument("--review-dir", default="outputs/review_queue")
    p_ap.add_argument("--llm-mode", choices=("auto", "heuristic", "openai_compat"), default="auto")
    p_ap.set_defaults(func=_cmd_autopilot)

    p_mrg = sub.add_parser("merge-resumes", help="Объединить 2+ резюме в единый Master Fact Ledger без потери слотов")
    p_mrg.add_argument("--files", nargs="+", required=True, help="Пути к исходным резюме (.docx, .json, .md, .txt)")
    p_mrg.add_argument("--include-current", action="store_true", help="Включить текущий --out профиль в слияние")
    p_mrg.add_argument("--out", default=LOCAL_PROFILE_PATH)
    p_mrg.add_argument("--candidate-id", default="cand_local_001")
    mrg_mode = p_mrg.add_mutually_exclusive_group()
    mrg_mode.add_argument("--preview", action="store_true")
    mrg_mode.add_argument("--confirm", metavar="REVISION")
    p_mrg.set_defaults(func=_cmd_merge_resumes)

    p_cf = sub.add_parser("coach-facts", help="CAR/STAR разбор силы формулировок и личной роли в профиле (без фабрикации)")
    p_cf.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_cf.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cf.add_argument("--vacancy-id")
    p_cf.set_defaults(func=_cmd_coach_facts)

    p_va = sub.add_parser("verify-ats", help="Круговая проверка читаемости одноколоночного .docx и фильтрации контактов для ATS")
    p_va.add_argument("--vacancy-id", default="osint_fintech_fresh")
    p_va.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_va.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_va.add_argument("--contact-scope", help="Разрешённые каналы контактов через запятую (например email)")
    p_va.add_argument("--now", default=FIXTURE_TIME)
    p_va.set_defaults(func=_cmd_verify_ats)

    p_a2a = sub.add_parser(
        "a2a-handshake",
        help="Zero-PII двустороннее рукопожатие Agent-to-Agent (A2A) и сводка Morning Brief для облачных агентов",
    )
    p_a2a.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_a2a.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_a2a.add_argument("--inquiry-file", help="JSON-файл запроса возможностей от агента работодателя")
    p_a2a.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_a2a.add_argument("--vacancy-id", help="Оценить конкретную вакансию из --vacancies как A2A-запрос")
    p_a2a.add_argument("--challenge-nonce", default="nonce_2027_a2a_handshake_01")
    p_a2a.add_argument("--morning-brief", action="store_true", help="Построить пакетную сводку Morning Brief по всем вакансиям")
    p_a2a.add_argument("--now", default=FIXTURE_TIME)
    p_a2a.set_defaults(func=_cmd_a2a_handshake)

    p_cac = sub.add_parser(
        "cloud-agent-config",
        help="Сгенерировать Zero-Secret манифест управления для Claude Duet, OpenAI Dots, Meta Muse и xAI Grok Bot",
    )
    p_cac.add_argument(
        "--platform",
        choices=("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot", "vps-mcp", "all"),
        default="all",
    )
    p_cac.add_argument("--mcp-url", default="http://127.0.0.1:8787/mcp")
    p_cac.add_argument("--inbox-dir", default="data/private/vacancies")
    p_cac.set_defaults(func=_cmd_cloud_agent_config)

    p_cos = sub.add_parser(
        "career-os",
        help="Снимок Personal Career OS: жизненный режим карьеры, здоровье фактов, рычаг навыков и A2A Morning Brief",
    )
    p_cos.add_argument(
        "--mode",
        choices=[m.value for m in CareerLifecycleMode],
        default=CareerLifecycleMode.ACTIVE_PRECISION.value,
    )
    p_cos.add_argument("--current-net-rub", type=int, help="Текущий чистый доход на руки для расчёта порога апгрейда")
    p_cos.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_cos.add_argument("--policy", default=DEFAULT_POLICY_PATH)
    p_cos.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_cos.add_argument("--now", default=FIXTURE_TIME)
    p_cos.set_defaults(func=_cmd_career_os)

    p_be = sub.add_parser(
        "blind-eval",
        help="Слепая разметка двумя рецензентами, согласование kappa и выбор порядка по профессиям (C1/C2/C4)",
    )
    be_sub = p_be.add_subparsers(dest="blind_eval_command", required=True)

    p_be_exp = be_sub.add_parser("export", help="Экспортировать обезличенную анкету без баллов программы")
    p_be_exp.add_argument("--bundle", required=True)
    p_be_exp.add_argument("--reviewer", required=True)
    p_be_exp.add_argument("--out", required=True)
    p_be_exp.add_argument("--seed", type=int, default=2026)
    p_be_exp.set_defaults(func=_cmd_blind_eval_export)

    p_be_rec = be_sub.add_parser("reconcile", help="Сверить листы двух рецензентов и применить арбитраж")
    p_be_rec.add_argument("--bundle", required=True)
    p_be_rec.add_argument("--sheet-a", required=True)
    p_be_rec.add_argument("--sheet-b", required=True)
    p_be_rec.add_argument("--adjudications")
    p_be_rec.add_argument("--out", required=True)
    p_be_rec.set_defaults(func=_cmd_blind_eval_reconcile)

    p_be_eval = be_sub.add_parser("evaluate", help="Оценить стратегии после согласования разметки (правило C4)")
    p_be_eval.add_argument("--bundle", required=True)
    p_be_eval.add_argument("--labels", required=True)
    p_be_eval.add_argument("--policy", default=DEFAULT_POLICY_PATH if Path(DEFAULT_POLICY_PATH).is_file() else None)
    p_be_eval.add_argument("--k", type=int, default=5)
    p_be_eval.add_argument("--min-profiles", type=int, default=2)
    p_be_eval.add_argument("--now", default=FIXTURE_TIME)
    p_be_eval.add_argument("--out")
    p_be_eval.set_defaults(func=_cmd_blind_eval_evaluate)

    p_sb = sub.add_parser("story-bank", help="Накопительный STAR+R банк историй (Zero-Fabrication, draft-only)")
    p_sb.add_argument("story_action", choices=("list", "add", "adapt"))
    p_sb.add_argument("question", nargs="?")
    p_sb.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_sb.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_sb.add_argument("--fact-ids", help="Список fact_id через запятую")
    p_sb.add_argument("--reflection", default="")
    p_sb.add_argument("--allow-self-declared", action="store_true")
    p_sb.set_defaults(func=_cmd_story_bank)

    p_fu = sub.add_parser("followup", help="График follow-up (3/7/14 дней) и черновики без отправки")
    p_fu.add_argument("followup_action", choices=("schedule", "draft"))
    p_fu.add_argument("--vacancy-id", required=True)
    p_fu.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_fu.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_fu.add_argument("--stage-override", choices=("OFFER_STAGE",))
    p_fu.add_argument("--now", default=FIXTURE_TIME)
    p_fu.set_defaults(func=_cmd_followup)

    p_rep = sub.add_parser("reply", help="Детерминированная классификация ответа работодателя (HITL)")
    p_rep_sub = p_rep.add_subparsers(dest="reply_action", required=True)
    p_rep_cls = p_rep_sub.add_parser("classify")
    p_rep_cls.add_argument("--vacancy-id", required=True)
    p_rep_cls.add_argument("--text", required=True)
    p_rep_cls.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_rep_cls.add_argument("--days-silent", type=int)
    p_rep_cls.set_defaults(func=_cmd_reply)

    p_gj = sub.add_parser("ghost-jobs", help="Поиск переопубликаций и зависших вакансий (advisory)")
    p_gj_sub = p_gj.add_subparsers(dest="ghost_action", required=True)
    p_gj_scan = p_gj_sub.add_parser("scan")
    p_gj_scan.add_argument("--db")
    p_gj_scan.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    p_gj_scan.add_argument("--now", default=FIXTURE_TIME)
    p_gj_scan.set_defaults(func=_cmd_ghost_jobs)

    p_off = sub.add_parser("offer", help="Разбор формулировок договора и расчёт Salary Gap (без юрсовета)")
    p_off_sub = p_off.add_subparsers(dest="offer_action", required=True)
    p_off_read = p_off_sub.add_parser("read")
    p_off_read.add_argument("--file", required=True)
    p_off_read.set_defaults(func=_cmd_offer)
    p_off_gap = p_off_sub.add_parser("salary-gap")
    p_off_gap.add_argument("--desired", type=int, required=True)
    p_off_gap.add_argument("--offered", type=int, required=True)
    p_off_gap.add_argument("--advertised", type=int)
    p_off_gap.add_argument("--competing", type=int)
    p_off_gap.add_argument("--currency", default="RUR")
    p_off_gap.add_argument("--gross", action="store_true")
    p_off_gap.add_argument("--different-market", action="store_true")
    p_off_gap.add_argument("--contract-file")
    p_off_gap.set_defaults(func=_cmd_offer)

    p_feed = sub.add_parser("import-career-feed", help="Локальный импорт JSON/CSV фидов карьерных страниц без OAuth")
    p_feed.add_argument("--input", required=True)
    p_feed.add_argument("--db")
    p_feed.add_argument("--out-inbox-dir")
    p_feed.add_argument("--max-age-days", type=int, default=30)
    p_feed.add_argument("--now")
    p_feed.set_defaults(func=_cmd_import_career_feed)

    p_sg = sub.add_parser("screening-gaps", help="Отчёт о требованиях без фактической опоры в резюме (без генерации ответов)")
    p_sg.add_argument("--vacancy-id")
    p_sg.add_argument("--vacancy-file")
    p_sg.add_argument("--db", default=DEFAULT_DEMO_DB_PATH)
    p_sg.add_argument("--profile", default=DEFAULT_PROFILE_PATH)
    p_sg.set_defaults(func=_cmd_screening_gaps)

    p_cred = sub.add_parser(
        "import-credentials",
        help="Локальный импорт подтверждений навыков (ЭТК/Госуслуги/hh.ru/W3C VC) в профиль без сети",
    )
    p_cred.add_argument("--input", required=True, help="Путь к локальному .json или .csv файлу подтверждений")
    p_cred.add_argument("--profile", default=LOCAL_PROFILE_PATH, help="Путь к профилю кандидата")
    p_cred.add_argument("--upgrade-matching-facts", action="store_true", help="Повысить verification_status совпадающих фактов")
    p_cred.add_argument("--now")
    cred_mode = p_cred.add_mutually_exclusive_group()
    cred_mode.add_argument("--preview", action="store_true", help="Предпросмотр без записи профиля (возвращает revision)")
    cred_mode.add_argument("--confirm", metavar="REVISION", help="Подтвердить запись профиля по полученной revision")
    p_cred.set_defaults(func=_cmd_import_credentials)

    p_ov = sub.add_parser(
        "export-oversight-log",
        help="Выгрузить обезличенный журнал человеческого контроля (структурный ориентир EU AI Act Art. 14)",
    )
    p_ov.add_argument("--db", default=DEFAULT_DEMO_DB_PATH, help="Путь к SQLite-базе")
    p_ov.add_argument("--out", help="Необязательный путь для сохранения JSON-отчёта")
    p_ov.set_defaults(func=_cmd_export_oversight_log)

    p_mon = sub.add_parser(
        "monetization-plan",
        help="Каталог 7 каналов Open-Core монетизации, юнит-экономика (симуляция) и ROI консультанта",
    )
    p_mon.add_argument("--oss-users", type=int, default=1000)
    p_mon.add_argument("--consultant-seats", type=int, default=15)
    p_mon.add_argument("--clients-per-month", type=int, default=12)
    p_mon.add_argument("--hourly-rate-rub", type=int, default=3500)
    p_mon.set_defaults(func=_cli._cmd_monetization_plan)

    p_ent = sub.add_parser(
        "verify-entitlement",
        help="Автономная проверка подписанной лицензии Ed25519/JCS без сетевых вызовов",
    )
    p_ent.add_argument("--file", required=True, help="Путь к JSON-файлу лицензии")
    p_ent.add_argument("--public-key-hex", required=True, help="Доверенный 32-байтовый публичный ключ Ed25519 (hex)")
    p_ent.add_argument("--now", help="Необязательное время проверки ISO-8601")
    p_ent.set_defaults(func=_cmd_verify_entitlement)

    p_dos = sub.add_parser(
        "consultant-dossier",
        help="Сгенерировать печатное white-label HTML-досье по вакансии со строгим CSP",
    )
    p_dos.add_argument("--profile", required=True, help="Путь к профилю кандидата")
    p_dos.add_argument("--out", required=True, help="Путь для сохранения HTML-досье")
    p_dos.add_argument("--vacancy-file", help="JSON-файл одной вакансии")
    p_dos.add_argument("--vacancy-id", help="ID вакансии в SQLite-базе")
    p_dos.add_argument("--db", default=DEFAULT_DEMO_DB_PATH, help="Путь к SQLite-базе")
    p_dos.add_argument("--brand", default="hh-agent Career Advisory", help="Название бренда консультанта")
    p_dos.add_argument("--note", default="", help="Краткий комментарий консультанта")
    p_dos.add_argument("--no-letter", action="store_true", help="Не включать черновик сопроводительного письма")
    p_dos.set_defaults(func=_cli._cmd_consultant_dossier)

    return parser
