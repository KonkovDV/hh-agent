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
from hh_agent.domain.errors import AlreadyRunningError, AuthRequiredError, HumanInterventionRequired
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    ExecutionMode,
    SearchQuerySpec,
    Vacancy,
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


@dataclass(frozen=True)
class AutopilotConfig:
    queries: tuple[str, ...] = ("Python Backend",)
    area: str = "1"
    per_page: int = 10
    hydrate: int = 5
    interval_minutes: int = 60


@dataclass
class AutopilotState:
    running: bool = False
    cycle_active: bool = False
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

    @staticmethod
    def automatic_submission_configured(policy: ApplicationPolicy) -> bool:
        return policy.mode is ExecutionMode.AUTO and policy.enable_real_apply and policy.auto_apply_enabled

    def _select_submitter(
        self,
        policy: ApplicationPolicy,
        hh_client: OfficialHHApiClient,
    ) -> tuple[ApplicationSubmitterPort, str]:
        if self.automatic_submission_configured(policy) and hh_client.access_token:
            return (
                OfficialApiSubmitter(
                    access_token=hh_client.access_token,
                    client=hh_client,
                    enable_official_submit=True,
                ),
                "official_oauth_auto",
            )
        return HITLAssistedSubmitter(self._review_dir), "hitl_review"

    def _configure_locked(
        self,
        queries: list[str] | tuple[str, ...] | None,
        area: str | None,
        per_page: int | None,
        hydrate: int | None,
        interval_minutes: int | None = None,
    ) -> AutopilotConfig:
        old = self._config
        self._config = AutopilotConfig(
            queries=tuple(q.strip() for q in (queries or old.queries) if q.strip()) or ("Python",),
            area=(area if area is not None else old.area).strip(),
            per_page=max(1, min(50, int(per_page if per_page is not None else old.per_page))),
            hydrate=max(0, min(20, int(hydrate if hydrate is not None else old.hydrate))),
            interval_minutes=(
                old.interval_minutes if interval_minutes is None else max(5, min(1440, int(interval_minutes)))
            ),
        )
        return self._config

    def _build_pipeline(
        self, repo: SQLiteStateRepository, hh_client: OfficialHHApiClient, settings: RuntimeSettings,
        ref: datetime,
    ) -> tuple[ApplicationPipeline, str]:
        policy = self._get_policy()
        llm = build_llm_provider(policy, settings, cache_repo=repo, provider_mode=self._llm_mode)
        submitter, submit_mode = self._select_submitter(policy, hh_client)
        cooldown = ChallengeCooldown()
        initial_stamps = repo.counted_timestamps_since(ref - timedelta(days=1))
        notifier = (
            TelegramNotifier(
                settings.tg_bot_token,
                settings.tg_admin_chat_id,
                admin_user_id=settings.tg_admin_user_id or None,
            )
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
        return pipeline, submit_mode

    def _begin_cycle_locked(self) -> None:
        self._state.cycle_active = True
        self._state.next_run_at = None
        self._state.paused_reason = None
        self._state.paused_guidance = None
        self._state.last_error = None

    def run_once(
        self,
        *,
        queries: list[str] | tuple[str, ...] | None = None,
        area: str | None = None,
        per_page: int | None = None,
        hydrate: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Разовый запуск не может заменить запросы работающего планировщика."""
        with self._ctl_lock:
            if self._state.running or self._state.cycle_active:
                raise AlreadyRunningError("Дождитесь конца цикла и поставьте автопилот на паузу.")
            config = self._configure_locked(queries, area, per_page, hydrate)
            cancel = self._stop_event = threading.Event()
            self._begin_cycle_locked()
        return self._run_cycle(config, cancel, now or utc_now())

    def _run_cycle(
        self, config: AutopilotConfig, cancel: threading.Event, ref: datetime,
    ) -> dict[str, Any]:
        counts: dict[str, int] = {}
        processed = 0
        stopped_reason: str | None = None
        paused_reason: str | None = None
        paused_guidance: str | None = None
        last_error: str | None = None
        submit_mode = "hitl_review"
        try:
            settings = self._get_settings()
            hh_client = self._get_hh_client()
            if self._oauth is not None and not cancel.is_set():
                try:
                    hh_client.access_token, _ = self._oauth.get_valid_access_token(env_token=settings.hh_access_token)
                except (RuntimeError, OSError, ValueError) as exc:
                    raise HumanInterventionRequired(
                        "HH_OAUTH_REFRESH_FAILED",
                        details={"human_guidance": "Переподключите аккаунт hh.ru через OAuth в панели."},
                    ) from exc

            fetched: dict[str, Vacancy] = {}
            for q in config.queries:
                if cancel.is_set():
                    break
                spec = SearchQuerySpec(text=q, area=config.area or None, per_page=config.per_page)
                for vac in hh_client.fetch_vacancies_hydrated(
                    spec, detail_limit=config.hydrate, pre_filter=lambda _: not cancel.is_set(),
                ):
                    fetched.setdefault(vac.vacancy_id, vac)

            if fetched and not cancel.is_set():
                with self._shared_lock, SQLiteStateRepository(self._db_path) as repo:
                    profile = self._get_profile()
                    pipeline, submit_mode = self._build_pipeline(repo, hh_client, settings, ref)
                    for vac in fetched.values():
                        if cancel.is_set():
                            break
                        res = pipeline.process_vacancy(vac, profile, now=ref)
                        counts[res.state.value] = counts.get(res.state.value, 0) + 1
                        processed += 1
                        if res.stop_cycle:
                            stopped_reason = res.reason
                            if res.reason not in {"BATCH_LIMIT_REACHED", "DAILY_LIMIT_REACHED"}:
                                paused_reason = res.reason
                                paused_guidance = "Проверьте последнюю карточку и статус отклика на hh.ru до перезапуска."
                            break
        except HumanInterventionRequired as exc:
            paused_reason = exc.reason
            paused_guidance = str(exc.details.get("human_guidance") or "Проверьте доступ на hh.ru вручную.")
        except AuthRequiredError:
            paused_reason = "HH_AUTH_REQUIRED"
            paused_guidance = "Проверьте подключение аккаунта hh.ru."
        except Exception as exc:
            # На границе фоновой задачи останавливаем повторы. Текст ответа API может содержать секреты.
            last_error = type(exc).__name__
            paused_reason = "CYCLE_FAILED"
            paused_guidance = "Цикл прерван. Проверьте подключение и настройки перед новым запуском."

        with self._ctl_lock:
            if paused_reason:
                cancel.set()
                self._state.running = False
            self._state.cycle_active = False
            self._state.cycles_completed += 1
            self._state.last_run_at = ref.isoformat()
            self._state.last_counts = counts
            self._state.last_processed = processed
            self._state.last_stopped_reason = (
                paused_reason or stopped_reason or ("STOP_REQUESTED" if cancel.is_set() else None)
            )
            self._state.paused_reason = paused_reason
            self._state.paused_guidance = paused_guidance
            self._state.last_error = last_error
            self._state.submit_mode = submit_mode
            if self._state.running:
                self._state.next_run_at = (utc_now() + timedelta(minutes=config.interval_minutes)).isoformat()
            return self._status_locked()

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
        """Повторный старт возвращает действующее расписание без его изменения."""
        with self._ctl_lock:
            if self._state.running:
                return self._status_locked()
            if self._state.cycle_active:
                raise AlreadyRunningError("Дождитесь завершения текущего цикла.")
            config = self._configure_locked(queries, area, per_page, hydrate, interval_minutes)
            cancel = self._stop_event = threading.Event()
            self._state.running = True
            self._state.paused_reason = None
            self._state.paused_guidance = None
            self._state.last_error = None
            delay = 0 if run_immediately else config.interval_minutes
            self._state.next_run_at = (utc_now() + timedelta(minutes=delay)).isoformat()
            self._thread = threading.Thread(
                target=self._loop, args=(config, cancel, delay), name="hh-agent-autopilot", daemon=True,
            )
            try:
                self._thread.start()
            except RuntimeError:
                self._state.running = False
                self._state.next_run_at = None
                raise
            return self._status_locked()

    def _loop(self, config: AutopilotConfig, cancel: threading.Event, delay: int) -> None:
        # У каждого расписания своё событие. Новый старт не оживляет предыдущий поток.
        while not cancel.wait(delay * 60.0):
            with self._ctl_lock:
                if cancel.is_set():
                    return
                self._begin_cycle_locked()
            self._run_cycle(config, cancel, utc_now())
            delay = config.interval_minutes

    def stop(self) -> dict[str, Any]:
        """Не прерывает запись карточки или сетевой запрос посередине операции."""
        with self._ctl_lock:
            self._stop_event.set()
            self._state.running = False
            self._state.next_run_at = None
            return self._status_locked()

    def status(self) -> dict[str, Any]:
        with self._ctl_lock:
            return self._status_locked()

    def _status_locked(self) -> dict[str, Any]:
        return {
            "running": self._state.running,
            "cycle_active": self._state.cycle_active,
            "stopping": self._state.cycle_active and self._stop_event.is_set(),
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
