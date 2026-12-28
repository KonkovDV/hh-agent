"""AutopilotController: автономный фоновый цикл поиска, оценки и подготовки откликов по официальному API hh.ru."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import AuthRequiredError, HumanInterventionRequired
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    ExecutionMode,
    SearchQuerySpec,
    utc_now,
)
from hh_agent.domain.ports import ApplicationSubmitterPort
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

from .hh_api_adapter import OfficialHHApiClient
from .hh_oauth import HHOAuthClient
from .notifiers import ConsoleNotifier, TelegramNotifier
from .runtime_config import RuntimeSettings, build_llm_provider
from .storage_sqlite import SQLiteStateRepository
from .submitter_hitl import HITLAssistedSubmitter, OfficialApiSubmitter


@dataclass
class AutopilotConfig:
    queries: tuple[str, ...] = ("Python Backend",)
    area: str = "1"
    per_page: int = 10
    hydrate: int = 5
    interval_minutes: int = 60


@dataclass
class AutopilotState:
    running: bool = False
    cycles_completed: int = 0
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_counts: dict[str, int] = field(default_factory=dict)
    last_processed: int = 0
    last_stopped_reason: str | None = None
    paused_reason: str | None = None
    paused_guidance: str | None = None
    last_error: str | None = None
    submit_mode: str = "hitl_review"


class AutopilotController:
    """Потокобезопасный фоновый контроллер автономных циклов с fail-closed остановкой."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        review_dir: str | Path,
        get_policy: Callable[[], ApplicationPolicy],
        get_profile: Callable[[], CandidateProfile],
        get_settings: Callable[[], RuntimeSettings],
        get_hh_client: Callable[[], OfficialHHApiClient],
        mandate_authority: MandateAuthority,
        shared_lock: threading.RLock,
        oauth_client: HHOAuthClient | None = None,
        llm_mode: str = "auto",
    ) -> None:
        self._db_path = str(db_path)
        self._review_dir = Path(review_dir)
        self._get_policy = get_policy
        self._get_profile = get_profile
        self._get_settings = get_settings
        self._get_hh_client = get_hh_client
        self._mandate = mandate_authority
        self._shared_lock = shared_lock
        self._oauth = oauth_client
        self._llm_mode = llm_mode

        self._ctl_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._config = AutopilotConfig()
        self._state = AutopilotState()

    def _select_submitter(
        self,
        policy: ApplicationPolicy,
        hh_client: OfficialHHApiClient,
    ) -> tuple[ApplicationSubmitterPort, str]:
        if (
            policy.mode is ExecutionMode.AUTO
            and policy.enable_real_apply
            and policy.auto_apply_enabled
            and bool(hh_client.access_token)
        ):
            return (
                OfficialApiSubmitter(
                    access_token=hh_client.access_token,
                    client=hh_client,
                    enable_official_submit=True,
                ),
                "official_oauth_auto",
            )
        return HITLAssistedSubmitter(self._review_dir), "hitl_review"

    def run_once(
        self,
        *,
        queries: list[str] | tuple[str, ...] | None = None,
        area: str | None = None,
        per_page: int | None = None,
        hydrate: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Выполняет один полный цикл: OAuth refresh -> поиск -> пайплайн -> сводка."""
        ref = now or utc_now()
        with self._ctl_lock:
            eff_queries = tuple(q.strip() for q in (queries or self._config.queries) if q.strip()) or ("Python",)
            eff_area = (area if area is not None else self._config.area).strip()
            eff_per_page = max(1, min(50, int(per_page if per_page is not None else self._config.per_page)))
            eff_hydrate = max(0, min(20, int(hydrate if hydrate is not None else self._config.hydrate)))
            self._config = AutopilotConfig(
                queries=eff_queries,
                area=eff_area,
                per_page=eff_per_page,
                hydrate=eff_hydrate,
                interval_minutes=self._config.interval_minutes,
            )

        policy = self._get_policy()
        profile = self._get_profile()
        settings = self._get_settings()
        hh_client = self._get_hh_client()

        # 1. Автообновление OAuth 2.0 токена, если настроен HHOAuthClient
        if self._oauth is not None:
            try:
                tok, _src = self._oauth.get_valid_access_token(env_token=settings.hh_access_token)
                if tok:
                    hh_client.access_token = tok
            except RuntimeError as exc:
                with self._ctl_lock:
                    self._state.last_run_at = ref.isoformat()
                    self._state.last_error = str(exc)
                    self._state.paused_reason = "HH_OAUTH_REFRESH_FAILED"
                    self._state.paused_guidance = "Переподключите аккаунт hh.ru через OAuth 2.0 в панели."
                return self.status()

        counts: dict[str, int] = {}
        processed = 0
        stopped_reason: str | None = None
        paused_reason: str | None = None
        paused_guidance: str | None = None
        last_error: str | None = None
        submit_mode = "hitl_review"

        try:
            fetched = []
            seen_ids: set[str] = set()
            for q in eff_queries:
                spec = SearchQuerySpec(text=q, area=eff_area or None, per_page=eff_per_page)
                items = hh_client.fetch_vacancies_hydrated(spec, detail_limit=eff_hydrate)
                for vac in items:
                    if vac.vacancy_id not in seen_ids:
                        seen_ids.add(vac.vacancy_id)
                        fetched.append(vac)

            with self._shared_lock, SQLiteStateRepository(self._db_path) as repo:
                llm = build_llm_provider(policy, settings, cache_repo=repo, provider_mode=self._llm_mode)
                submitter, submit_mode = self._select_submitter(policy, hh_client)
                cooldown = ChallengeCooldown()
                initial_stamps = repo.counted_timestamps_since(ref - timedelta(days=1))
                notifier = (
                    TelegramNotifier(settings.tg_bot_token, settings.tg_admin_chat_id)
                    if settings.tg_enabled and settings.tg_bot_token and settings.tg_admin_chat_id
                    else ConsoleNotifier()
                )
                pipeline = ApplicationPipeline(
                    policy=policy,
                    repository=repo,
                    submitter=submitter,
                    tier0_filter=Tier0Filter(policy),
                    tier1_scorer=Tier1HybridScorer(),
                    slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
                    judge=MirrorHHJudge(llm, policy),
                    cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
                    circuit_breaker=CircuitBreaker(
                        failure_threshold=policy.breaker_failure_threshold,
                        reset_after_sec=policy.breaker_reset_after_sec,
                    ),
                    challenge_cooldown=cooldown,
                    daily_limiter=RollingDailyLimiter(policy.max_daily_applications, initial=initial_stamps),
                    batch_limiter=BatchLimiter(policy.batch_size),
                    work_window=WorkWindow(policy.work_window_start_hour, policy.work_window_end_hour),
                    pacer=PacingController(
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
                    ),
                    notifier=notifier,
                    bandit_router=ThompsonSamplingRouter(),
                    mandate_authority=self._mandate,
                    enable_notary_gate=True,
                )
                for vac in fetched:
                    res = pipeline.process_vacancy(vac, profile, now=ref)
                    counts[res.state.value] = counts.get(res.state.value, 0) + 1
                    processed += 1
                    if res.stop_cycle:
                        stopped_reason = res.reason
                        break
        except HumanInterventionRequired as exc:
            paused_reason = exc.reason
            paused_guidance = str(
                exc.details.get("human_guidance")
                or "Требуется ручное действие пользователя на hh.ru (пауза автопилота)."
            )
            stopped_reason = exc.reason
            # Автоматическая пауза фонового цикла при 403 / CAPTCHA / ограничениях
            self._stop_event.set()
            with self._ctl_lock:
                self._state.running = False
        except (AuthRequiredError, RuntimeError, ValueError) as exc:
            last_error = str(exc)
            stopped_reason = type(exc).__name__

        with self._ctl_lock:
            self._state.cycles_completed += 1
            self._state.last_run_at = ref.isoformat()
            self._state.last_counts = counts
            self._state.last_processed = processed
            self._state.last_stopped_reason = stopped_reason
            self._state.paused_reason = paused_reason
            self._state.paused_guidance = paused_guidance
            self._state.last_error = last_error
            self._state.submit_mode = submit_mode
            if self._state.running:
                nxt = ref + timedelta(minutes=self._config.interval_minutes)
                self._state.next_run_at = nxt.isoformat()
            else:
                self._state.next_run_at = None

        return self.status()

    def start(
        self,
        *,
        queries: list[str] | tuple[str, ...] | None = None,
        area: str | None = None,
        per_page: int | None = None,
        hydrate: int | None = None,
        interval_minutes: int = 60,
        run_immediately: bool = True,
    ) -> dict[str, Any]:
        """Запускает фоновый периодический цикл автопилота."""
        eff_interval = max(5, min(1440, int(interval_minutes)))
        with self._ctl_lock:
            eff_queries = tuple(q.strip() for q in (queries or self._config.queries) if q.strip()) or ("Python",)
            eff_area = (area if area is not None else self._config.area).strip()
            eff_per_page = max(1, min(50, int(per_page if per_page is not None else self._config.per_page)))
            eff_hydrate = max(0, min(20, int(hydrate if hydrate is not None else self._config.hydrate)))
            self._config = AutopilotConfig(
                queries=eff_queries,
                area=eff_area,
                per_page=eff_per_page,
                hydrate=eff_hydrate,
                interval_minutes=eff_interval,
            )
            if self._state.running and self._thread is not None and self._thread.is_alive():
                return self.status()
            self._stop_event.clear()
            self._state.running = True
            self._state.paused_reason = None
            self._state.paused_guidance = None
            self._state.last_error = None
            first_next = utc_now() + timedelta(minutes=0 if run_immediately else eff_interval)
            self._state.next_run_at = first_next.isoformat()

            def _loop() -> None:
                if not run_immediately and self._stop_event.wait(eff_interval * 60.0):
                    return
                while not self._stop_event.is_set():
                    self.run_once()
                    if self._stop_event.wait(eff_interval * 60.0):
                        break

            self._thread = threading.Thread(target=_loop, name="hh-agent-autopilot", daemon=True)
            self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        """Мягко останавливает фоновый цикл автопилота."""
        self._stop_event.set()
        thread = self._thread
        with self._ctl_lock:
            self._state.running = False
            self._state.next_run_at = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._ctl_lock:
            return {
                "running": self._state.running,
                "config": {
                    "queries": list(self._config.queries),
                    "area": self._config.area,
                    "per_page": self._config.per_page,
                    "hydrate": self._config.hydrate,
                    "interval_minutes": self._config.interval_minutes,
                },
                "cycles_completed": self._state.cycles_completed,
                "last_run_at": self._state.last_run_at,
                "next_run_at": self._state.next_run_at,
                "last_counts": dict(self._state.last_counts),
                "last_processed": self._state.last_processed,
                "last_stopped_reason": self._state.last_stopped_reason,
                "paused_reason": self._state.paused_reason,
                "paused_guidance": self._state.paused_guidance,
                "last_error": self._state.last_error,
                "submit_mode": self._state.submit_mode,
            }
