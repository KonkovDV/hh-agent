"""Операционные подкоманды воронки, MCP, Web UI, OAuth, автопилота и A2A."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import secrets
import sys
import time
from datetime import timedelta
from pathlib import Path

from hh_agent.application.a2a_protocol import (
    build_agent_morning_brief,
    build_cloud_agent_profile,
    evaluate_a2a_inquiry,
    inquiry_from_dict,
)
from hh_agent.application.ats_templates import preview_llm_payload
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.career_os import CareerLifecycleMode, evaluate_personal_career_os, vacancy_to_a2a_inquiry
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.claim_verifier import ClaimVerifier, OutputLeakGuard
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import approval_revision, review_draft
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scheduler import CycleRunner
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.application.skill_graph import analyze_career_gap
from hh_agent.domain.errors import ConfigValidationError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    ChatQuestion,
    ExecutionMode,
    SearchQuerySpec,
    parse_iso_dt,
    utc_now,
)
from hh_agent.infrastructure.agent_connect import connect_all_agents
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource, OfficialHHApiClient
from hh_agent.infrastructure.hh_oauth import HHOAuthClient, HHOAuthConfig
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_policy, vacancy_from_dict
from hh_agent.infrastructure.notifiers import ConsoleNotifier, TelegramInteractiveBot, TelegramNotifier
from hh_agent.infrastructure.runtime_config import build_llm_provider, load_runtime_settings
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
    instance_lock,
)

from ..mcp_server import MCPToolRegistry
from ..protocol_2027 import build_a2a_agent_card, build_vc_claim_bundle, redact_public_fields
from .common import (
    DEFAULT_POLICY_PATH,
    DEFAULT_PROFILE_PATH,
    FIXTURE_TIME,
    LOCAL_POLICY_PATH,
    LOCAL_PROFILE_PATH,
    _cli_attr,
)


def _build_pipeline(
    policy: ApplicationPolicy,
    repo: SQLiteStateRepository,
    review_dir: str | Path,
    *,
    policy_path: str | Path | None = None,
    llm_mode: str = "heuristic",
    notifier: ConsoleNotifier | TelegramNotifier | None = None,
    mandate_authority: MandateAuthority | None = None,
) -> tuple[ApplicationPipeline, PacingController, BatchLimiter]:
    settings = load_runtime_settings(policy_path)
    llm = build_llm_provider(policy, settings, cache_repo=repo, provider_mode=llm_mode)
    linter = AntiSlopLinter(policy)
    cooldown = ChallengeCooldown()
    pacer = PacingController(
        PacingProfile(
            base_delay=policy.pacing_base_delay,
            long_pause_chance=policy.pacing_long_pause_chance,
            long_pause=policy.pacing_long_pause,
            micro_rest_every=policy.pacing_micro_rest_every,
            micro_rest=policy.pacing_micro_rest,
            rest_after_applies=policy.pacing_rest_after_applies,
            rest_seconds=policy.pacing_rest_seconds,
        ),
        cooldown=cooldown,
    )
    batch = BatchLimiter(policy.batch_size)
    initial_stamps = repo.counted_timestamps_since(utc_now() - timedelta(days=1))
    if mandate_authority is None:
        raw_key = os.environ.get("HH_AGENT_MANDATE_KEY", "").encode("utf-8")
        key = raw_key if len(raw_key) >= 32 else secrets.token_bytes(32)
        eff_mandate: MandateAuthority = MandateAuthority(key)
    else:
        eff_mandate = mandate_authority
    pipeline = ApplicationPipeline(
        policy=policy,
        repository=repo,
        submitter=HITLAssistedSubmitter(review_dir),
        tier0_filter=Tier0Filter(policy),
        tier1_scorer=Tier1HybridScorer(),
        slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
        judge=MirrorHHJudge(llm, policy),
        cover_letter_gen=CoverLetterGenerator(llm, linter),
        circuit_breaker=CircuitBreaker(
            failure_threshold=policy.breaker_failure_threshold,
            reset_after_sec=policy.breaker_reset_after_sec,
        ),
        challenge_cooldown=cooldown,
        daily_limiter=RollingDailyLimiter(policy.max_daily_applications, initial=initial_stamps),
        batch_limiter=batch,
        work_window=WorkWindow(policy.work_window_start_hour, policy.work_window_end_hour),
        pacer=pacer,
        notifier=notifier or ConsoleNotifier(),
        bandit_router=ThompsonSamplingRouter(),
        mandate_authority=eff_mandate,
        enable_notary_gate=True,
    )
    return pipeline, pacer, batch

def _cmd_demo(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    if args.mode:
        policy = dataclasses.replace(policy, mode=ExecutionMode(args.mode))
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None

    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        results = pipeline.run_batch(vacancies, profile, now=ref_now)
        stats = repo.get_funnel_stats()

    print(f"=== Результаты прогона hh-agent demo (mode={policy.mode.value}) ===")
    for r in results:
        t1 = f"{r.tier1_score:.2f}" if r.tier1_score is not None else "-"
        js = f"{r.judge_score:.2f}" if r.judge_score is not None else "-"
        res = r.resume_id or "-"
        print(
            f"[{r.vacancy_id}] {r.state.value:<20} | resume={res:<18} | "
            f"T1={t1:<4} | Judge={js:<4} | {r.reason}"
        )
    print("\n=== Воронка SQLite ===")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"\nКарточки HITL-ревью сохранены в: {Path(args.review_dir).resolve()}")
    return 0

def _cmd_queue(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        if args.mark_viewed:
            repo.mark_manual_viewed(args.mark_viewed)
            print(f"Помечено просмотренным: {args.mark_viewed}")
        items = repo.list_manual_queue()
    if not items:
        print("Ручная очередь пуста.")
        return 0
    print(f"=== Ручная очередь ({len(items)}) ===")
    for item in items:
        mark = " (просмотрено)" if item.viewed else ""
        url = f" | {item.action_url}" if item.action_url else ""
        print(f"- [{item.vacancy_id}] {item.reason}: {item.preview}{url}{mark}")
    return 0

def _cmd_run(args: argparse.Namespace) -> int:
    if args.live and args.now:
        raise ConfigValidationError("--now доступен только для локальных данных")
    policy_path = args.policy or (LOCAL_POLICY_PATH if args.live else DEFAULT_POLICY_PATH)
    profile_path = args.profile or (LOCAL_PROFILE_PATH if args.live else DEFAULT_PROFILE_PATH)
    policy = load_policy(policy_path)
    if args.mode:
        policy = dataclasses.replace(policy, mode=ExecutionMode(args.mode))
    profile = load_candidate_profile(profile_path)
    settings = load_runtime_settings(policy_path)
    ref_now = None if args.live else parse_iso_dt(args.now or FIXTURE_TIME)
    notifier: ConsoleNotifier | TelegramNotifier = ConsoleNotifier()
    if args.telegram and settings.tg_bot_token and settings.tg_admin_chat_id:
        notifier = TelegramNotifier(
            settings.tg_bot_token,
            settings.tg_admin_chat_id,
            admin_user_id=settings.tg_admin_user_id or None,
        )

    queries: list[SearchQuerySpec] | None = None
    if args.live:
        source: FixtureVacancySource | OfficialHHApiClient = _cli_attr("OfficialHHApiClient", OfficialHHApiClient)(
            access_token=settings.hh_access_token,
            hh_user_agent=settings.hh_user_agent,
        )
        queries = [
            SearchQuerySpec(
                text=args.query,
                area=args.area,
                per_page=min(50, args.per_page),
            )
        ]
    else:
        source = FixtureVacancySource(args.vacancies)

    with instance_lock(args.lock_file), SQLiteStateRepository(args.db) as repo:
        pipeline, pacer, batch = _build_pipeline(
            policy,
            repo,
            args.review_dir,
            policy_path=policy_path,
            llm_mode=args.llm_mode or ("auto" if args.live else "heuristic"),
            notifier=notifier,
        )
        if args.live and queries is not None:
            client = source
            assert isinstance(client, OfficialHHApiClient)
            vacs = client.fetch_vacancies_hydrated(queries[0], detail_limit=args.hydrate)
            results = pipeline.run_batch(vacs, profile, now=ref_now)
            counts: dict[str, int] = {}
            for item in results:
                counts[item.state.value] = counts.get(item.state.value, 0) + 1
            print(f"Live-цикл: processed={len(results)}, counts={counts}")
            return 0
        runner = CycleRunner(
            source=source,
            pipeline=pipeline,
            pacer=pacer,
            batch_limiter=batch,
            sleeper=(lambda s: None) if args.fixture else time.sleep,
        )
        summaries = runner.run_forever(
            profile,
            interval_sec=args.interval_sec,
            max_cycles=args.max_cycles,
            now=ref_now,
        )
    for idx, summary in enumerate(summaries, start=1):
        print(f"Цикл {idx}: processed={summary.processed}, counts={summary.counts}, stopped={summary.stopped_reason}")
    return 0

def _cmd_chat_draft(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    question = ChatQuestion(vacancy_id=args.vacancy_id, text=args.question)
    verifier = ClaimVerifier()
    guard = OutputLeakGuard()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            copilot = EmployerChatCoPilot(
                LocalHeuristicLLMProvider(),
                clarification_repo=repo,
                claim_verifier=verifier,
                leak_guard=guard,
            )
            reply = copilot.draft_reply(question, profile)
    else:
        copilot = EmployerChatCoPilot(
            LocalHeuristicLLMProvider(),
            claim_verifier=verifier,
            leak_guard=guard,
        )
        reply = copilot.draft_reply(question, profile)
    print(json.dumps(
        {
            "needs_human_escalation": reply.needs_human_escalation,
            "escalation_reason": reply.escalation_reason,
            "sla_minutes": reply.sla_minutes,
            "cited_fact_ids": reply.cited_fact_ids,
            "reply_text": reply.reply_text,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0

def _cmd_history(args: argparse.Namespace) -> int:
    if not Path(args.db).is_file():
        print("Не найдена база. Проверьте путь --db.", file=sys.stderr)
        return 1
    with SQLiteStateRepository(args.db) as repo:
        if repo.get_application(args.vacancy_id) is None:
            print("Карточка не найдена.", file=sys.stderr)
            return 1
        print(json.dumps(repo.vacancy_history(args.vacancy_id), ensure_ascii=False, indent=2))
    return 0

def _cmd_stats(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        print(json.dumps(repo.get_funnel_stats(), ensure_ascii=False, indent=2))
    return 0

def _cmd_review_draft(args: argparse.Namespace) -> int:
    if not Path(args.db).is_file():
        raise ValueError("База откликов не найдена.")
    profile = load_candidate_profile(args.profile) if args.profile else None
    with SQLiteStateRepository(args.db) as repo:
        record = repo.get_application(args.vacancy_id)
        if record is None:
            raise ValueError("Отклик не найден.")
        review = review_draft(record, profile)
        print(json.dumps({
            "vacancy_id": record.vacancy_id,
            "resume_id": record.resume_id,
            "state": record.state.value,
            "cover_letter": record.cover_letter,
            "approval_revision": approval_revision(record) if record.state is ApplicationState.APPROVED else None,
            **review,
        }, ensure_ascii=False, indent=2))
    return 0 if review["status"] == "ready" else 1

def _cmd_approve(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        profile = load_candidate_profile(args.profile) if args.profile else None
        record = pipeline.approve_draft(args.vacancy_id, profile=profile, expected_revision=args.revision)
        print(f"Черновик {record.vacancy_id} одобрен ({record.state.value}). После отправки на hh.ru выполните confirm-sent.")
    return 0

def _cmd_revoke(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(load_policy(args.policy), repo, args.review_dir)
        record = pipeline.revoke_approval(args.vacancy_id, expected_revision=args.approval_revision)
        print(f"Одобрение отозвано. Черновик {record.vacancy_id} снова на проверке.")
    return 0

def _cmd_confirm_sent(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        record = pipeline.confirm_submitted(args.vacancy_id, expected_revision=args.approval_revision)
        print(
            f"Отправка {record.vacancy_id} подтверждена: {record.state.value} "
            f"(submitted_at={record.submitted_at.isoformat() if record.submitted_at else None})"
        )
    return 0

def _cmd_recheck(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(load_policy(args.policy), repo, args.review_dir, llm_mode="heuristic")
        item = pipeline.recheck(args.vacancy_id, profile, requirement=args.requirement)
        print(f"{item.vacancy_id} · {item.state.value} · {item.reason}")
    return 0

def _cmd_redraft(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(policy, repo, args.review_dir)
        targets = (
            [
                r.vacancy_id
                for r in repo.list_applications()
                if r.state is ApplicationState.AWAITING_APPROVAL
            ]
            if args.all
            else [args.vacancy_id]
        )
        if not targets:
            print("Нет откликов в состоянии AWAITING_APPROVAL.")
            return 0
        for vid in targets:
            vac = repo.get_vacancy(vid)
            if vac is None:
                print(f"Вакансия не найдена в БД: {vid}", file=sys.stderr)
                return 1
            rec = pipeline.redraft_awaiting(vac, profile, reselect_slot=args.reselect_slot)
            print(f"Черновик обновлён: {rec.vacancy_id} ({rec.state.value}, chars={len(rec.cover_letter or '')})")
    return 0

def _cmd_mcp_tools(args: argparse.Namespace) -> int:
    registry = MCPToolRegistry(tool_profile=args.tool_profile)
    print(json.dumps(registry.list_tools(), ensure_ascii=False, indent=2))
    return 0

def _cmd_verify_audit(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        ok, count_or_id, reason = repo.verify_audit_chain()
    if ok:
        print(f"AUDIT CHAIN OK: проверено событий = {count_or_id}")
        return 0
    print(f"AUDIT CHAIN TAMPERED: id={count_or_id}, reason={reason}", file=sys.stderr)
    return 2

def _cmd_purge(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        result = repo.purge_expired_data(retention_days=args.retention_days)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

def _cmd_export_csv(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        count = repo.export_funnel_csv(args.out)
    print(f"Экспортировано строк (CSV-safe): {count} -> {Path(args.out).resolve()}")
    return 0

def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    from ..mcp_server import build_registry_from_env

    registry = build_registry_from_env(
        tool_profile=args.tool_profile,
        policy_path=args.policy,
        profile_path=args.profile,
        db_path=args.db,
    )
    if args.transport == "stdio":
        registry.serve_stdio_binary()
        return 0

    from ..mcp_http import serve_mcp_http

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

def _cmd_mcp_config(args: argparse.Namespace) -> int:
    policy_abs = str(Path(args.policy).resolve())
    profile_abs = str(Path(args.profile).resolve())
    db_abs = str(Path(args.db).resolve())
    http_url = f"http://{args.host}:{args.port}/mcp"

    if args.client == "codex":
        rendered = (
            "[mcp_servers.hh-agent]\n"
            'command = "hh-agent-mcp"\n'
            'args = ["--transport", "stdio"]\n'
            f'env = {{ HH_AGENT_POLICY = "{policy_abs}", HH_AGENT_PROFILE = "{profile_abs}", HH_AGENT_DB = "{db_abs}" }}\n'
        ).replace("\\", "/")
    elif args.client == "codex-live":
        env_abs = str(Path(args.env_file).resolve()).replace("\\", "/") if args.env_file else ""
        bridge_args = ["mcp-bridge", "--url", http_url]
        if env_abs:
            bridge_args.extend(["--env-file", env_abs])
        args_toml = ", ".join(json.dumps(a) for a in bridge_args)
        rendered = (
            "[mcp_servers.hh-agent]\n"
            'command = "hh-agent"\n'
            f"args = [{args_toml}]\n"
            'env = { PYTHONUTF8 = "1" }\n'
        )
    elif args.client == "http":
        payload: dict[str, object] = {
            "mcpServers": {
                "hh-agent": {
                    "type": "http",
                    "url": http_url,
                    "headers": {
                        "Authorization": f"Bearer ${{{args.auth_token_env}}}",
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "vscode":
        payload = {
            "servers": {
                "hh-agent": {
                    "type": "stdio",
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "antigravity-live":
        env_abs = str((Path(args.env_file)).resolve()) if args.env_file else ""
        bridge_env: dict[str, str] = {
            "HH_AGENT_MCP_URL": http_url,
            "PYTHONUTF8": "1",
        }
        if env_abs:
            bridge_env["HH_AGENT_ENV_FILE"] = env_abs
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent",
                    "args": ["mcp-bridge"],
                    "env": bridge_env,
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    elif args.client == "antigravity":
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    else:
        # claude-desktop / cursor
        payload = {
            "mcpServers": {
                "hh-agent": {
                    "command": "hh-agent-mcp",
                    "args": ["--transport", "stdio"],
                    "env": {
                        "HH_AGENT_POLICY": policy_abs,
                        "HH_AGENT_PROFILE": profile_abs,
                        "HH_AGENT_DB": db_abs,
                    },
                }
            }
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 0

def _cmd_mcp_bridge(args: argparse.Namespace) -> int:
    from ..mcp_bridge import serve_stdio_bridge

    env_path = Path(args.env_file) if args.env_file else None
    return serve_stdio_bridge(
        mcp_url=args.url,
        env_file=env_path,
        token_env=args.auth_token_env,
        prefer_env=bool(getattr(args, "prefer_env", False)),
    )

def _cmd_agent_card(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    profile = load_candidate_profile(args.profile)
    seed = None
    if args.signing_seed_file:
        with Path(args.signing_seed_file).open("rb") as stream:
            seed = stream.read(33)
        if len(seed) != 32:
            raise ValueError("Expected exactly 32 binary bytes for the Agent Card signing seed")
    payload = {
        "agentCard": build_a2a_agent_card(profile, policy, signing_seed=seed),
        "verifiableCredentials": build_vc_claim_bundle(profile),
    }
    print(json.dumps(redact_public_fields(payload, profile), ensure_ascii=False, indent=2))
    return 0

def _cmd_clarify(args: argparse.Namespace) -> int:
    with SQLiteStateRepository(args.db) as repo:
        cid = repo.add_clarification(args.question, args.answer)
    print(json.dumps({"clarification_id": cid, "question_pattern": args.question, "active": True}, ensure_ascii=False))
    return 0

def _cmd_serve(args: argparse.Namespace) -> int:
    from ..web_dashboard import serve_web_dashboard

    policy = load_policy(args.policy)
    profile_path = Path(args.profile or LOCAL_PROFILE_PATH)
    fallback = args.fallback_profile or (DEFAULT_PROFILE_PATH if not args.profile else None)
    profile = load_candidate_profile(fallback if fallback and not profile_path.exists() else profile_path)
    if profile_path.resolve() == Path(DEFAULT_PROFILE_PATH).resolve():
        profile_path = Path(LOCAL_PROFILE_PATH)
    token = os.environ.get(args.auth_token_env) or None
    serve_web_dashboard(
        policy=policy,
        profile=profile,
        db_path=args.db,
        review_dir=args.review_dir,
        policy_path=args.policy,
        profile_path=profile_path,
        host=args.host,
        port=args.port,
        enable_mcp=args.with_mcp,
        tool_profile=args.tool_profile,
        auth_token=token,
        allowed_origins=tuple(args.allowed_origin),
        allowed_hosts=tuple(args.allowed_host),
        llm_mode=args.llm_mode,
        open_browser=args.open_browser,
        inbox_dir=args.inbox_dir,
        daily_backup_dir=args.daily_backup_dir,
    )
    return 0

def _cmd_bot_telegram(args: argparse.Namespace) -> int:
    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    settings = load_runtime_settings(args.policy)
    notifier = TelegramNotifier(
        settings.tg_bot_token,
        settings.tg_admin_chat_id,
        admin_user_id=settings.tg_admin_user_id or None,
    )
    client = _cli_attr("OfficialHHApiClient", OfficialHHApiClient)(settings.hh_access_token, hh_user_agent=settings.hh_user_agent)
    bot = TelegramInteractiveBot(notifier, hh_client=client)
    with SQLiteStateRepository(args.db) as repo:
        pipeline, _, _ = _build_pipeline(
            policy,
            repo,
            args.review_dir,
            policy_path=args.policy,
            llm_mode=args.llm_mode,
            notifier=notifier,
        )
        bot.run_polling(
            pipeline=pipeline,
            repo=repo,
            profile=profile,
            poll_interval_sec=args.poll_interval,
        )
    return 0

def _cmd_career_gap(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            vacancies = repo.list_vacancies(limit=100)
    else:
        vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    report = analyze_career_gap(profile, vacancies, use_demand_weights=bool(getattr(args, "demand_weights", False)))
    print(json.dumps(dataclasses.asdict(report), ensure_ascii=False, indent=2))
    return 0

def _cmd_prompt_preview(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile) if args.profile and Path(args.profile).is_file() else None
    text = args.text if args.text is not None else Path(args.file).read_text(encoding="utf-8")
    print(json.dumps(preview_llm_payload(text, profile), ensure_ascii=False, indent=2))
    return 0

def _cmd_connect_agents(args: argparse.Namespace) -> int:
    result = connect_all_agents(
        mcp_url=args.url,
        env_file=args.env_file,
        workspace_root=Path.cwd(),
        antigravity_config_path=args.antigravity_config,
        codex_config_path=args.codex_config,
        client=args.client,
        dry_run=args.dry_run,
        verify_live=not args.no_probe,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    probe = result["live_probe"]
    return 1 if probe is not None and not probe["reachable"] else 0

def _cmd_hh_oauth_status(args: argparse.Namespace) -> int:
    settings = load_runtime_settings(args.policy if Path(args.policy).is_file() else None)
    client = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    print(json.dumps(client.status(env_token=settings.hh_access_token), ensure_ascii=False, indent=2))
    return 0

def _cmd_hh_oauth_url(args: argparse.Namespace) -> int:
    settings = load_runtime_settings(args.policy if Path(args.policy).is_file() else None)
    client = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    state = client.issue_state()
    print(
        json.dumps(
            {
                "authorize_url": client.build_authorize_url(state),
                "redirect_uri": client.config.redirect_uri,
                "state": state,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

def _cmd_autopilot(args: argparse.Namespace) -> int:
    import threading

    policy = load_policy(args.policy)
    profile = load_candidate_profile(args.profile)
    settings = load_runtime_settings(args.policy)
    oauth = HHOAuthClient(
        HHOAuthConfig(
            client_id=settings.hh_client_id,
            client_secret=settings.hh_client_secret,
            redirect_uri=settings.hh_oauth_redirect_uri,
            token_path=Path(settings.hh_token_path),
            user_agent=settings.hh_user_agent,
        )
    )
    hh_client = _cli_attr("OfficialHHApiClient", OfficialHHApiClient)(
        access_token=settings.hh_access_token,
        hh_user_agent=settings.hh_user_agent,
        token_refresher=lambda: oauth.get_valid_access_token(env_token=settings.hh_access_token)[0],
    )
    raw_key = os.environ.get("HH_AGENT_MANDATE_KEY", "").encode("utf-8")
    mandate = MandateAuthority(raw_key if len(raw_key) >= 32 else secrets.token_bytes(32))
    ctl = AutopilotController(
        db_path=args.db,
        review_dir=args.review_dir,
        get_policy=lambda: policy,
        get_profile=lambda: profile,
        get_settings=lambda: settings,
        get_hh_client=lambda: hh_client,
        mandate_authority=mandate,
        shared_lock=threading.RLock(),
        oauth_client=oauth,
        llm_mode=args.llm_mode,
    )
    queries = list(args.query) if args.query else ["Python Backend"]
    if args.once or args.max_cycles == 1:
        st = ctl.run_once(queries=queries, area=args.area, per_page=args.per_page, hydrate=args.hydrate)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    cycles = max(1, int(args.max_cycles)) if args.max_cycles else None
    done = 0
    last_status: dict[str, object] = {}
    while True:
        last_status = ctl.run_once(queries=queries, area=args.area, per_page=args.per_page, hydrate=args.hydrate)
        done += 1
        if last_status.get("paused_reason"):
            break
        if cycles is not None and done >= cycles:
            break
        time.sleep(max(5, int(args.interval_min)) * 60.0)
    print(json.dumps(last_status, ensure_ascii=False, indent=2))
    return 0

def _cmd_a2a_handshake(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    ref_now = parse_iso_dt(args.now) if getattr(args, "now", None) else utc_now()

    if args.inquiry_file:
        raw_inq = load_json(args.inquiry_file)
        if not isinstance(raw_inq, dict):
            raise ValueError("Файл A2A-запроса должен содержать JSON-объект")
        if "challenge_nonce" not in raw_inq:
            raw_inq = {**raw_inq, "challenge_nonce": args.challenge_nonce}
        inq = inquiry_from_dict(raw_inq)
        pres = evaluate_a2a_inquiry(inq, profile, policy=policy, now=ref_now)
        print(json.dumps(pres.to_dict(), ensure_ascii=False, indent=2))
        return 0

    vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    if args.vacancy_id and not args.morning_brief:
        matched = [v for v in vacs if v.vacancy_id == args.vacancy_id]
        if not matched:
            raise ValueError(f"Вакансия {args.vacancy_id!r} не найдена в {args.vacancies}")
        inq = vacancy_to_a2a_inquiry(matched[0], challenge_nonce=args.challenge_nonce)
        pres = evaluate_a2a_inquiry(inq, profile, policy=policy, now=ref_now)
        print(json.dumps(pres.to_dict(), ensure_ascii=False, indent=2))
        return 0

    presentations = [
        evaluate_a2a_inquiry(
            vacancy_to_a2a_inquiry(v, challenge_nonce=f"{args.challenge_nonce}_{idx}"),
            profile,
            policy=policy,
            now=ref_now,
        )
        for idx, v in enumerate(vacs)
    ]
    brief = build_agent_morning_brief(presentations)
    print(json.dumps(brief, ensure_ascii=False, indent=2))
    return 0

def _cmd_cloud_agent_config(args: argparse.Namespace) -> int:
    platforms = (
        ("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot", "vps-mcp")
        if args.platform == "all"
        else (args.platform,)
    )
    payload: dict[str, object]
    if len(platforms) == 1:
        payload = build_cloud_agent_profile(
            platforms[0],
            mcp_url=args.mcp_url,
            inbox_dir=args.inbox_dir,
        )
    else:
        payload = {
            "platforms": {
                p: build_cloud_agent_profile(p, mcp_url=args.mcp_url, inbox_dir=args.inbox_dir)
                for p in platforms
            }
        }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0

def _cmd_career_os(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    policy = load_policy(args.policy) if args.policy and Path(args.policy).exists() else ApplicationPolicy()
    vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    ref_now = parse_iso_dt(args.now) if getattr(args, "now", None) else utc_now()
    mode = CareerLifecycleMode(args.mode)
    report = evaluate_personal_career_os(
        profile,
        vacs,
        mode=mode,
        policy=policy,
        current_net_salary_rub=args.current_net_rub,
        now=ref_now,
    )
    print(json.dumps(redact_public_fields(report, profile), ensure_ascii=False, indent=2))
    return 0
