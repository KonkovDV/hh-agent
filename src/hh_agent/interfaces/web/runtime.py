"""Состояние панели управления, фоновые сервисы и оркестрация хранилища."""

from __future__ import annotations

import base64
import dataclasses
import hmac
import json
import secrets
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Final

from hh_agent import __version__
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import (
    approval_revision,
    batch_reviewer,
    build_screening_gap_report,
    describe_card_funnel_stage,
)
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.market_intelligence import compute_sector_arbitrage
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.precision_strategy import FunnelDiagnosticsEngine
from hh_agent.application.profile_comparison import compare_profiles
from hh_agent.application.profile_merge import merge_candidate_profiles
from hh_agent.application.radar_tools import KanbanTrackerEngine, parse_hh_jobposting_html
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import DraftChangedError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    ExecutionMode,
    Vacancy,
    utc_now,
)
from hh_agent.domain.salary_tax import mrot_info_for_date
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.backup import export_workspace_backup
from hh_agent.infrastructure.career_page_import import import_career_feed, reconcile_inbox_updates
from hh_agent.infrastructure.daily_backups import DailyBackups
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient, hh_api_access_advisory
from hh_agent.infrastructure.hh_oauth import HHOAuthClient, HHOAuthConfig
from hh_agent.infrastructure.llm_providers import classify_model_provenance
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.runtime_config import (
    build_llm_provider,
    file_revision,
    import_resume_text_to_profile,
    import_resume_to_profile,
    list_profile_snapshots,
    load_runtime_settings,
    rollback_profile_snapshot,
    save_profile_json,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.infrastructure.vacancy_inbox import VacancyInbox
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
)
from hh_agent.safety.jcs_merkle import build_journal_merkle

from ..attestation_export import build_human_oversight_log
from ..mcp_http import safe_equal_str
from ..mcp_server import MCPToolRegistry
from .jd_ingest import _clarification

_MAX_FEED_UPLOAD_BYTES: Final = 4 * 1024 * 1024
_MAX_WEB_FEED_PROCESS: Final = 64
_OAUTH_STATE_TTL_SEC: Final = 600.0
_OAUTH_STATE_MAX_SIZE: Final = 128
_ALLOWED_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN"}
)


def _facade_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("hh_agent.interfaces.web_dashboard")
    return getattr(facade, name, default) if facade is not None else default


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    return str(obj)


def _resolve_fixture_path(filename: str) -> Path:
    candidates = (
        Path("data/fixtures") / filename,
        Path(__file__).resolve().parents[4] / "data" / "fixtures" / filename,
        Path("/app/data/fixtures") / filename,
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"Fixture not found: {filename}")


class _DashboardRuntime:
    def __init__(
        self,
        *,
        policy: ApplicationPolicy,
        profile: CandidateProfile,
        db_path: str | Path,
        review_dir: str | Path,
        policy_path: str | Path | None = None,
        profile_path: str | Path | None = None,
        enable_mcp: bool = False,
        tool_profile: str = "full",
        llm_mode: str = "auto",
        hh_client: OfficialHHApiClient | None = None,
    ) -> None:
        self.policy = policy
        self.profile = profile
        self.db_path = str(db_path)
        self.review_dir = Path(review_dir)
        self.review_dir.mkdir(parents=True, exist_ok=True)
        self.policy_path = policy_path
        self.profile_path = Path(profile_path) if profile_path is not None else None
        self.settings = load_runtime_settings(policy_path)
        self.enable_mcp = enable_mcp
        self.tool_profile = tool_profile
        self.llm_mode = llm_mode
        self.lock = threading.RLock()
        self.mandate_authority = MandateAuthority(secrets.token_bytes(32))
        self.oauth_client = HHOAuthClient(
            HHOAuthConfig(
                client_id=self.settings.hh_client_id,
                client_secret=self.settings.hh_client_secret,
                redirect_uri=self.settings.hh_oauth_redirect_uri,
                token_path=Path(self.settings.hh_token_path),
                user_agent=self.settings.hh_user_agent,
            )
        )
        self._oauth_states: dict[str, float] = {}
        if hh_client is not None:
            self.hh_client = hh_client
        else:
            self.hh_client = OfficialHHApiClient(
                access_token=self.settings.hh_access_token,
                hh_user_agent=self.settings.hh_user_agent,
                token_refresher=lambda: self.oauth_client.get_valid_access_token(
                    env_token=self.settings.hh_access_token
                )[0],
            )
        self.inbox: VacancyInbox | None = None
        self.backups: DailyBackups | None = None
        self.autopilot = AutopilotController(
            db_path=self.db_path,
            review_dir=self.review_dir,
            get_policy=lambda: self.policy,
            get_profile=lambda: self.profile,
            get_settings=lambda: self.settings,
            get_hh_client=lambda: self.hh_client,
            mandate_authority=self.mandate_authority,
            shared_lock=self.lock,
            oauth_client=self.oauth_client,
            llm_mode=self.llm_mode,
        )
        self.mcp_registry = MCPToolRegistry(policy=policy, profile=profile, db_path=self.db_path, tool_profile=self.tool_profile)
        self.csrf_token = secrets.token_hex(24)
        self._import_key = secrets.token_bytes(32)
        self._profile_file_revision = file_revision(self.profile_path) if self.profile_path else None

    def register_oauth_state(self, state: str) -> None:
        now = time.monotonic()
        with self.lock:
            expired = [k for k, ts in self._oauth_states.items() if now - ts > _OAUTH_STATE_TTL_SEC]
            for k in expired:
                del self._oauth_states[k]
            self._oauth_states[state] = now
            while len(self._oauth_states) > _OAUTH_STATE_MAX_SIZE:
                oldest = min(self._oauth_states, key=self._oauth_states.__getitem__)
                del self._oauth_states[oldest]

    def consume_oauth_state(self, state: str) -> str | None:
        now = time.monotonic()
        with self.lock:
            expired = [k for k, ts in self._oauth_states.items() if now - ts > _OAUTH_STATE_TTL_SEC]
            for k in expired:
                del self._oauth_states[k]
            for expected in list(self._oauth_states):
                if self.oauth_client.verify_state(expected, state):
                    del self._oauth_states[expected]
                    return expected
        return None

    def import_profile(self, body: dict[str, Any], *, preview: bool) -> dict[str, Any]:
        """Подтверждение действительно только для просмотренного ввода и текущей версии."""
        raw = body.get("raw_text")
        fmt = body.get("format", "auto")
        candidate = body.get("candidate_id", "cand_local_001")
        persist = body.get("persist", True)
        if not isinstance(raw, str) or not isinstance(fmt, str) or not isinstance(persist, bool):
            raise ValueError("Проверьте формат резюме и режим сохранения")
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("Нужен идентификатор профиля")
        raw, fmt, candidate = raw.strip(), fmt.strip().lower(), candidate.strip()
        payload = json.dumps([raw, fmt, candidate, persist], ensure_ascii=False).encode("utf-8")
        with self.lock:
            revision = hmac.digest(self._import_key, payload, "sha256").hex()
            confirmation = body.get("revision")
            if not preview and (not isinstance(confirmation, str) or not safe_equal_str(confirmation, revision)):
                raise DraftChangedError("Сначала сравните текущий профиль с новым резюме.")
            target = self.profile_path if persist else None
            if target and file_revision(target) != self._profile_file_revision:
                raise DraftChangedError("Файл профиля изменился вне панели. Перезапустите сервер и повторите сравнение.")
            proposed = import_resume_text_to_profile(raw, fmt=fmt, candidate_id=candidate)
            if preview:
                return {
                    "comparison": compare_profiles(self.profile, proposed),
                    "revision": revision, "will_persist": target is not None,
                }
            registry = MCPToolRegistry(policy=self.policy, profile=proposed, db_path=self.db_path, tool_profile=self.tool_profile)
            if target:
                save_profile_json(proposed, target, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(target)
            self.profile = proposed
            self.mcp_registry = registry
            self._import_key = secrets.token_bytes(32)
            return {
                "city": proposed.city, "total_years_experience": proposed.total_years_experience,
                "slots_count": len(proposed.resume_slots), "facts_count": len(proposed.evidence_facts),
                "persisted_path": target.name if target else None,
            }

    def list_snapshots(self) -> list[dict[str, Any]]:
        with self.lock:
            return list_profile_snapshots(self.profile_path) if self.profile_path else []

    def merge_profile(self, body: dict[str, Any], *, preview: bool) -> dict[str, Any]:
        """Атомарное слияние нового резюме (или списка sources) с текущим профилем через ревизию."""
        include_current = body.get("include_current", True)
        persist = body.get("persist", True)
        candidate = body.get("candidate_id", "cand_local_001")
        if not isinstance(include_current, bool) or not isinstance(persist, bool):
            raise ValueError("Параметры include_current и persist должны быть логическими.")
        if not isinstance(candidate, str) or not candidate.strip():
            raise ValueError("Нужен идентификатор профиля.")
        candidate = candidate.strip()

        raw_sources = body.get("sources")
        parsed_inputs: list[tuple[str, str]] = []
        if isinstance(raw_sources, list) and raw_sources:
            for item in raw_sources:
                if not isinstance(item, dict):
                    raise ValueError("Каждый элемент sources должен быть объектом.")
                r_txt = item.get("raw_text")
                r_fmt = item.get("format", "auto")
                if not isinstance(r_txt, str) or not r_txt.strip() or not isinstance(r_fmt, str):
                    raise ValueError("Укажите непустой raw_text и format для каждого резюме.")
                parsed_inputs.append((r_txt.strip(), r_fmt.strip().lower()))
        else:
            r_txt = body.get("raw_text")
            r_fmt = body.get("format", "auto")
            if not isinstance(r_txt, str) or not r_txt.strip() or not isinstance(r_fmt, str):
                raise ValueError("Передайте raw_text или непустой список sources для объединения.")
            parsed_inputs.append((r_txt.strip(), r_fmt.strip().lower()))

        if not include_current and len(parsed_inputs) < 2:
            raise ValueError("Без include_current передайте минимум два резюме в sources.")

        payload = json.dumps(["merge", parsed_inputs, include_current, candidate, persist], ensure_ascii=False).encode("utf-8")
        with self.lock:
            revision = hmac.digest(self._import_key, payload, "sha256").hex()
            confirmation = body.get("revision")
            if not preview and (not isinstance(confirmation, str) or not safe_equal_str(confirmation, revision)):
                raise DraftChangedError("Сначала выполните предварительный просмотр слияния (merge-preview).")
            target = self.profile_path if persist else None
            if target and file_revision(target) != self._profile_file_revision:
                raise DraftChangedError("Файл профиля изменился вне панели. Перезапустите сервер и повторите сравнение.")
            imported = [
                import_resume_text_to_profile(txt, fmt=fmt, candidate_id=candidate)
                for txt, fmt in parsed_inputs
            ]
            to_merge = [self.profile, *imported] if include_current else imported
            merge_res = merge_candidate_profiles(to_merge, candidate_id=candidate)
            if preview:
                return {
                    "merge_summary": merge_res.summary_dict(),
                    "comparison": compare_profiles(self.profile, merge_res.merged_profile),
                    "revision": revision,
                    "will_persist": target is not None,
                }
            merged = merge_res.merged_profile
            registry = MCPToolRegistry(policy=self.policy, profile=merged, db_path=self.db_path, tool_profile=self.tool_profile)
            if target:
                save_profile_json(merged, target, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(target)
            self.profile = merged
            self.mcp_registry = registry
            self._import_key = secrets.token_bytes(32)
            return {
                "merge_summary": merge_res.summary_dict(),
                "slots_count": len(merged.resume_slots),
                "facts_count": len(merged.evidence_facts),
                "persisted_path": target.name if target else None,
            }

    def rollback_profile(self, snapshot_id: str) -> dict[str, Any]:
        with self.lock:
            if self.profile_path is None:
                raise ValueError("Путь файла профиля не настроен для отката.")
            info = rollback_profile_snapshot(
                self.profile_path, snapshot_id, expected_revision=self._profile_file_revision,
            )
            restored = load_candidate_profile(self.profile_path)
            self.profile = restored
            self.mcp_registry = MCPToolRegistry(policy=self.policy, profile=restored, db_path=self.db_path, tool_profile=self.tool_profile)
            self._profile_file_revision = file_revision(self.profile_path)
            self._import_key = secrets.token_bytes(32)
            return info

    def _ingest_local(self, vacancy: Vacancy) -> str:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            saved = repo.get_vacancy(vacancy.vacancy_id)
            if (saved is not None and dataclasses.replace(vacancy, published_at=saved.published_at) == saved
                    and repo.get_application(vacancy.vacancy_id) is not None):
                return "duplicate"
            pipeline = self._build_pipeline(repo, local_only=True)
            pipeline.process_vacancy(vacancy, self.profile)
            return "processed"

    def _reconcile_inbox(self, updates: list[tuple[Vacancy, bool]]) -> None:
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            reconcile_inbox_updates(repo, updates)

    def start_inbox(self, directory: Path) -> None:
        if self.inbox is not None:
            raise ValueError("Папка уже подключена")
        self.inbox = VacancyInbox(
            directory, self._ingest_local, profile_ready=self._profile_ready, reconcile=self._reconcile_inbox,
        )
        self.inbox.start()

    def _profile_ready(self) -> bool:
        return self.profile_path is not None and self.profile_path.is_file()

    def start_daily_backups(self, directory: Path) -> None:
        if self.backups is not None:
            raise ValueError("Ежедневное копирование уже запущено")

        def create(target: Path) -> bool:
            with self.lock:
                if not self._profile_ready() or not Path(self.db_path).is_file():
                    return False
                result = export_workspace_backup(self.db_path, target, profile_path=self.profile_path)
                return "candidate_profile.json" in result["files"]

        self.backups = DailyBackups(directory, create)
        self.backups.start()

    def _build_pipeline(self, repo: SQLiteStateRepository, *, demo: bool = False, local_only: bool = False) -> ApplicationPipeline:
        policy = self.policy
        if local_only:
            policy = dataclasses.replace(
                policy, mode=ExecutionMode.APPROVAL, auto_apply_enabled=False, enable_real_apply=False,
            )
        mode = "heuristic" if demo or local_only else self.llm_mode
        llm_builder = _facade_attr("build_llm_provider", build_llm_provider)
        llm = llm_builder(policy, self.settings, cache_repo=repo, provider_mode=mode)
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
        initial = repo.counted_timestamps_since(utc_now() - timedelta(days=1))
        return ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(self.review_dir),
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
            daily_limiter=RollingDailyLimiter(policy.max_daily_applications, initial=initial),
            batch_limiter=BatchLimiter(policy.batch_size),
            work_window=WorkWindow(policy.work_window_start_hour, policy.work_window_end_hour),
            pacer=pacer,
            bandit_router=ThompsonSamplingRouter(),
            mandate_authority=self.mandate_authority,
            enable_notary_gate=True,
        )

    def get_state(self) -> dict[str, Any]:
        review_states = (
            ApplicationState.AWAITING_APPROVAL,
            ApplicationState.APPROVED,
            ApplicationState.PAUSED_HUMAN_ACTION,
        )
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            records = repo.list_application_summaries()
            review_records = repo.list_applications_by_states(review_states)
            vac_summaries = repo.list_vacancy_summaries(limit=100)
            funnel = repo.get_funnel_stats()
            chain_ok, chain_detail, _, merkle_root, tree_size = repo.verify_audit_and_merkle()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            clarifications = repo.list_clarifications()
            bandit_arms = repo.bandit_get_arms()
            review_vacs = repo.get_vacancies_by_ids([r.vacancy_id for r in review_records])
            prof_snap = self.profile
            prof_path_name = self.profile_path.name if self.profile_path else None
        review_items: list[dict[str, Any]] = []
        inspect_draft = batch_reviewer(prof_snap)
        for rec in review_records:
            vac = review_vacs.get(rec.vacancy_id)
            review_items.append(
                {
                    "vacancy_id": rec.vacancy_id,
                    "employer_id": rec.employer_id,
                    "employer_name": vac.employer_name if vac else None,
                    "title": vac.title if vac else None,
                    "hh_url": vac.hh_url if vac else None,
                    "state": rec.state.value,
                    "resume_id": rec.resume_id,
                    "letter_style": rec.letter_style,
                    "tier1_score": rec.tier1_score,
                    "judge_score": rec.judge_score,
                    "cover_letter": rec.cover_letter,
                    "review": inspect_draft(rec),
                    "approval_revision": approval_revision(rec) if rec.state is ApplicationState.APPROVED else None,
                    "pause_reason": rec.pause_reason,
                    "funnel_stage": describe_card_funnel_stage(rec, vacancy=vac),
                    "clarification": _clarification(rec.report_json, rec.pause_reason),
                    "requirement_text": vac.description if vac and rec.pause_reason == "NO_CRITERIA" else None,
                }
            )
        kanban_board = KanbanTrackerEngine().build_board(records)
        sched = ResumeFreshnessScheduler()
        findings = UnifiedProfileAuditor(sched).audit(prof_snap)
        diagnostics = FunnelDiagnosticsEngine().diagnose(funnel.get("by_state", {}))
        return {
            "version": __version__,
            "db_name": Path(self.db_path).name,
            "mcp_enabled": self.enable_mcp,
            "profile_meta": {
                "city": prof_snap.city,
                "total_years_experience": prof_snap.total_years_experience,
                "slots_count": len(prof_snap.resume_slots),
                "facts_count": len(prof_snap.evidence_facts),
                "persisted_path": prof_path_name,
            },
            "vacancies": vac_summaries,
            "clarifications_count": sum(1 for c in clarifications if c.get("active")),
            "bandit_arms": [dataclasses.asdict(a) for a in bandit_arms],
            "funnel": funnel,
            "kanban": {
                "total_cards": kanban_board.total_cards,
                "columns": {k: [dataclasses.asdict(c) for c in v] for k, v in kanban_board.columns.items()},
                "reminders": [dataclasses.asdict(r) for r in kanban_board.reminders],
            },
            "review_items": review_items,
            "slots": [
                {
                    "resume_id": s.resume_id,
                    "title": s.title,
                    "visible_to_all": s.visible_to_all,
                    "age_days": round(sched.age_days(s), 1),
                    "next_bump_utc": sched.next_bump_time(s).isoformat(),
                }
                for s in prof_snap.resume_slots
            ],
            "profile_findings": [dataclasses.asdict(f) for f in findings],
            "diagnostics": [dataclasses.asdict(d) for d in diagnostics],
            "integrity": {
                "audit_chain_ok": chain_ok,
                "audit_events": chain_detail if chain_ok else None,
                "state_event_consistency_ok": cons_ok,
                "mismatches": mismatches,
                "merkle_root_sha256": merkle_root,
                "merkle_tree_size": tree_size,
            },
            "oauth": self.oauth_client.status(env_token=self.settings.hh_access_token),
            "autopilot": self.autopilot.status(),
            "inbox": self.inbox.status() if self.inbox else None,
        }

    def upload_resume_file(
        self,
        *,
        filename: str,
        content_b64: str,
        candidate_id: str = "cand_local_001",
        persist: bool = True,
    ) -> dict[str, Any]:
        """Безопасная загрузка файла резюме (.docx/.txt/.md/.json) из браузера с автоснимком отката."""
        suffix = Path(filename or "resume.txt").suffix.lower()
        if suffix not in {".docx", ".txt", ".md", ".json"}:
            raise ValueError("Поддерживаются только файлы .docx, .txt, .md и .json")
        try:
            raw_bytes = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("Некорректное содержимое base64 файла") from exc
        if not raw_bytes or len(raw_bytes) > 4 * 1024 * 1024:
            raise ValueError("Файл пуст или превышает допустимый размер 4 МиБ")
        with tempfile.TemporaryDirectory(prefix="hh-upload-") as tmp:
            tmp_file = Path(tmp) / f"upload{suffix}"
            tmp_file.write_bytes(raw_bytes)
            imported = import_resume_to_profile(tmp_file, candidate_id=candidate_id)
        with self.lock:
            registry = MCPToolRegistry(
                policy=self.policy,
                profile=imported,
                db_path=self.db_path,
                tool_profile=self.tool_profile,
            )
            saved_name: str | None = None
            if persist and self.profile_path is not None:
                save_profile_json(imported, self.profile_path, expected_revision=self._profile_file_revision)
                self._profile_file_revision = file_revision(self.profile_path)
                saved_name = self.profile_path.name
            self.profile = imported
            self.mcp_registry = registry
        return {
            "imported": True,
            "filename": Path(filename).name,
            "slots_count": len(imported.resume_slots),
            "facts_count": len(imported.evidence_facts),
            "persisted_to": saved_name,
        }

    def get_readiness_2027(self) -> dict[str, Any]:
        """Обезличенная сводка готовности к 2027 году (МРОТ, пивот API, 243-ФЗ, Art. 14, пробелы скрининга)."""
        ref = utc_now()
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            vacs = repo.list_vacancies(limit=200)
            records = repo.list_applications_by_states(
                (ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION)
            )
            events = repo.list_merkle_events()
            prof_snap = self.profile
            pol_snap = self.policy
            has_oauth = bool(self.hh_client.access_token or self.settings.hh_access_token)
            eff_base_url = None if self.llm_mode == "heuristic" else self.settings.llm_base_url
            eff_model = "local_heuristic" if self.llm_mode == "heuristic" else self.settings.llm_model
        merkle_root, _ = build_journal_merkle(events)
        tree_size = len(events)
        mrot_rub, mrot_year = mrot_info_for_date(ref.date())
        api_advisory = hh_api_access_advisory(has_oauth_token=has_oauth, as_of=ref.date())
        model_prov = classify_model_provenance(
            eff_base_url,
            eff_model,
            ru_cloud_only=pol_snap.ru_cloud_only,
        )
        sector_arb = compute_sector_arbitrage(vacs, min_cell=3, as_of=ref)
        oversight = build_human_oversight_log(events, merkle_root_hex=merkle_root)
        vac_map = {v.vacancy_id: v for v in vacs}
        gap_items: list[dict[str, Any]] = []
        for rec in records:
            if rec.state not in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION}:
                continue
            vac = vac_map.get(rec.vacancy_id)
            if vac is None:
                continue
            gap = build_screening_gap_report(vac, prof_snap, policy=pol_snap)
            gap_items.append(
                {
                    "vacancy_id": rec.vacancy_id,
                    "state": rec.state.value,
                    "backed_count": int(gap["backed_count"]),
                    "partial_count": int(gap["partial_count"]),
                    "unanswerable_count": int(gap["unanswerable_count"]),
                }
            )
            if len(gap_items) >= 25:
                break
        return {
            "schema_version": "hh-agent-readiness-2027/v1",
            "version": __version__,
            "zero_pii": True,
            "as_of_utc": ref.isoformat(),
            "mrot": {
                "year": mrot_year,
                "gross_rub": mrot_rub,
                "is_2027_rate": mrot_year >= 2027,
            },
            "hh_api_pivot": api_advisory,
            "model_provenance": model_prov,
            "sector_arbitrage": sector_arb,
            "oversight_summary": {
                "summary": oversight["summary"],
                "merkle_tree_size": tree_size,
                "merkle_root_sha256": merkle_root,
                "log_sha256": oversight["log_sha256"],
                "zero_pii": True,
            },
            "screening_gaps": {
                "checked_cards": len(gap_items),
                "cards_with_gaps": sum(1 for item in gap_items if item["unanswerable_count"] > 0),
                "items": gap_items,
            },
        }

    def export_oversight_log(self) -> dict[str, Any]:
        """Экспорт обезличенного журнала человеческого контроля (ориентир EU AI Act Art. 14)."""
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            events = repo.list_merkle_events()
        merkle_root, _ = build_journal_merkle(events)
        return build_human_oversight_log(events, merkle_root_hex=merkle_root)

    def ingest_career_feed_upload(
        self,
        *,
        filename: str,
        content_b64: str,
        max_age_days: int = 30,
    ) -> dict[str, Any]:
        """Безопасный импорт локального фида (.json/.csv) или HTML-вакансии (.html/.htm) без автоотправки."""
        suffix = Path(filename or "feed.json").suffix.lower()
        if suffix not in {".json", ".csv", ".html", ".htm"}:
            raise ValueError("Поддерживаются только файлы .json, .csv, .html и .htm")
        if not isinstance(max_age_days, int) or isinstance(max_age_days, bool) or not 1 <= max_age_days <= 365:
            raise ValueError("max_age_days должен быть целым числом от 1 до 365")
        try:
            raw_bytes = base64.b64decode(content_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ValueError("Некорректное содержимое base64 файла") from exc
        if not raw_bytes or len(raw_bytes) > _MAX_FEED_UPLOAD_BYTES or b"\x00" in raw_bytes:
            raise ValueError("Файл фида пуст, содержит NUL-байты или превышает лимит 4 МиБ")

        safe_name = Path(filename).name
        if suffix in {".json", ".csv"}:
            with tempfile.TemporaryDirectory(prefix="hh-feed-upload-") as tmp:
                tmp_file = Path(tmp) / f"feed{suffix}"
                tmp_file.write_bytes(raw_bytes)
                with self.lock, SQLiteStateRepository(self.db_path) as repo:
                    report = import_career_feed(tmp_file, repository=repo, max_age_days=max_age_days)
                    ids = dict.fromkeys((*report.created_ids, *report.updated_ids, *report.matched_unchanged_ids))
                    states = repo.open_vacancy_states(list(ids))
                    pending = [vid for vid in ids if vid in states and states[vid] is None]
                    max_process = int(_facade_attr("_MAX_WEB_FEED_PROCESS", _MAX_WEB_FEED_PROCESS))
                    target_ids = pending[:max_process]
                    pipeline = self._build_pipeline(repo, local_only=True)
                    processed: list[dict[str, Any]] = []
                    for vid in target_ids:
                        vac = repo.get_vacancy(vid)
                        if vac is None or vac.archived:
                            continue
                        res = pipeline.process_vacancy(vac, self.profile)
                        processed.append(
                            {
                                "vacancy_id": res.vacancy_id,
                                "title": res.title,
                                "state": res.state.value,
                                "reason": res.reason,
                                "judge_score": res.judge_score,
                            }
                        )
                    final_states = repo.open_vacancy_states(list(ids))
            return {
                "imported_kind": "career_feed",
                "remaining_count": sum(state is None for state in final_states.values()),
                "review_count": sum(state is ApplicationState.PAUSED_HUMAN_ACTION for state in final_states.values()),
                "filename": safe_name,
                "hitl_enforced": True,
                "source_origin": report.source_origin,
                "total_rows": report.total_rows,
                "created_ids": list(report.created_ids),
                "updated_ids": list(report.updated_ids),
                "matched_unchanged_ids": list(report.matched_unchanged_ids),
                "closed_removed_ids": list(report.closed_removed_ids),
                "stale_removed_ids": list(report.stale_removed_ids),
                "invalid_rows": report.invalid_rows,
                "processed": processed,
            }

        raw_text = raw_bytes.decode("utf-8", errors="replace")
        parsed = parse_hh_jobposting_html(raw_text)
        vac = parsed["vacancy"]
        with self.lock, SQLiteStateRepository(self.db_path) as repo:
            res = self._build_pipeline(repo, local_only=True).process_vacancy(vac, self.profile)
        return {
            "imported_kind": "hh_html",
            "filename": safe_name,
            "hitl_enforced": True,
            "status": parsed["status"],
            "is_open": parsed["is_open"],
            "valid_through": parsed["valid_through"],
            "processed": [
                {
                    "vacancy_id": res.vacancy_id,
                    "title": res.title,
                    "state": res.state.value,
                    "reason": res.reason,
                    "judge_score": res.judge_score,
                }
            ],
        }
