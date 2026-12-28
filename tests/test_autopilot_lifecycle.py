"""Планировщик и разовый поиск делят один цикл. Все ответы hh.ru заменены локальными данными."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hh_agent.application.pipeline import ApplicationPipeline, PipelineItemResult
from hh_agent.domain.errors import AlreadyRunningError, AuthRequiredError, HumanInterventionRequired
from hh_agent.domain.models import ApplicationPolicy, ApplicationState, ExecutionMode
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.hh_oauth import HHOAuthClient
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import RuntimeSettings
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety import MandateAuthority

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "fixtures"


@pytest.fixture
def client() -> Mock:
    stub = Mock(spec=OfficialHHApiClient)
    stub.access_token = None
    stub.fetch_vacancies_hydrated.return_value = load_vacancies(FIXTURES / "sample_vacancies_osint.json")[:2]
    return stub


@pytest.fixture
def controller(tmp_path: Path, client: Mock) -> AutopilotController:
    return AutopilotController(
        db_path=tmp_path / "state.db",
        review_dir=tmp_path / "review",
        get_policy=lambda: ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        get_profile=lambda: load_candidate_profile(FIXTURES / "candidate_profile.example.json"),
        get_settings=RuntimeSettings,
        get_hh_client=lambda: client,
        shared_lock=threading.RLock(),
        mandate_authority=MandateAuthority(b"k" * 32),
        llm_mode="heuristic",
    )


def wait_for_exit(controller: AutopilotController) -> None:
    worker = controller._thread
    assert worker is not None
    worker.join(timeout=3)
    assert not worker.is_alive(), "Поток должен завершиться без ожидания следующего интервала"


def test_stop_during_search_discards_late_results(
    controller: AutopilotController, client: Mock, tmp_path: Path,
) -> None:
    started, release = threading.Event(), threading.Event()
    batch = client.fetch_vacancies_hydrated.return_value

    def search(*args: Any, **kwargs: Any) -> list[Any]:
        started.set()
        assert release.wait(5)
        return batch

    client.fetch_vacancies_hydrated.side_effect = search
    controller.start(queries=["Python", "Java"])
    try:
        assert started.wait(3)
        assert controller.status()["cycle_active"]
        assert controller.status()["next_run_at"] is None
        with pytest.raises(AlreadyRunningError):
            controller.run_once(queries=["Go"])
        stopping = controller.stop()
        assert stopping["stopping"] and not stopping["running"]
        assert stopping["config"]["queries"] == ["Python", "Java"]
        with pytest.raises(AlreadyRunningError):
            controller.start()
    finally:
        release.set()
    wait_for_exit(controller)
    client.fetch_vacancies_hydrated.assert_called_once()
    assert not (tmp_path / "state.db").exists()
    stopped = controller.status()
    assert stopped["last_stopped_reason"] == "STOP_REQUESTED"
    assert not stopped["cycle_active"] and not stopped["stopping"]
    assert stopped["last_processed"] == 0
    assert controller.start(run_immediately=False)["running"]
    controller.stop()
    wait_for_exit(controller)


@pytest.mark.parametrize(
    "error, reason",
    [
        (HumanInterventionRequired("CAPTCHA"), "CAPTCHA"),
        (AuthRequiredError("private-input"), "HH_AUTH_REQUIRED"),
        (OSError("private-input"), "CYCLE_FAILED"),
    ],
)
def test_search_failure_stops_scheduler(
    controller: AutopilotController, client: Mock, error: Exception, reason: str,
) -> None:
    client.fetch_vacancies_hydrated.side_effect = error
    controller.start(queries=["A", "B"])
    wait_for_exit(controller)
    paused = controller.status()
    assert paused["paused_reason"] == reason
    assert paused["paused_guidance"] and paused["next_run_at"] is None
    assert not paused["running"] and not paused["cycle_active"]
    assert "private-input" not in json.dumps(paused)
    client.fetch_vacancies_hydrated.assert_called_once()


def test_oauth_failure_does_not_schedule_retry_or_reuse_counts(
    controller: AutopilotController, client: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert controller.run_once()["last_processed"] == 2
    oauth = Mock(spec=HHOAuthClient)
    oauth.get_valid_access_token.side_effect = RuntimeError("private-response")
    monkeypatch.setattr(controller, "_oauth", oauth)
    controller.start()
    wait_for_exit(controller)
    paused = controller.status()
    assert paused["paused_reason"] == "HH_OAUTH_REFRESH_FAILED"
    assert not paused["running"] and paused["next_run_at"] is None
    assert paused["last_processed"] == 0 and paused["last_counts"] == {}
    assert "private-response" not in json.dumps(paused)
    client.fetch_vacancies_hydrated.assert_called_once()


@pytest.mark.parametrize("reason", ["UNCERTAIN_SUBMISSION", "HH_API_FORBIDDEN", "BATCH_LIMIT_REACHED"])
def test_pipeline_halt_reaches_scheduler(
    controller: AutopilotController, reason: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = ApplicationState.UNCERTAIN if reason == "UNCERTAIN_SUBMISSION" else ApplicationState.PAUSED_HUMAN_ACTION
    process = Mock(return_value=PipelineItemResult("1", "Dev", "Test", state, None, None, None, reason, stop_cycle=True))
    monkeypatch.setattr(ApplicationPipeline, "process_vacancy", process)
    if reason == "BATCH_LIMIT_REACHED":
        assert controller.run_once()["paused_reason"] is None
    else:
        controller.start()
        wait_for_exit(controller)
        paused = controller.status()
        assert paused["paused_reason"] == reason
        assert not paused["running"] and paused["next_run_at"] is None
    assert controller.status()["last_stopped_reason"] == reason
    process.assert_called_once()


@pytest.mark.parametrize("auto", [False, True])
def test_web_repeat_start_keeps_schedule_and_rejects_overlap(tmp_path: Path, client: Mock, auto: bool) -> None:
    server, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(
            mode=ExecutionMode.AUTO if auto else ExecutionMode.APPROVAL,
            enable_real_apply=auto, auto_apply_enabled=auto,
        ),
        profile=load_candidate_profile(FIXTURES / "candidate_profile.example.json"),
        db_path=tmp_path / "web.db",
        review_dir=tmp_path / "review",
        host="127.0.0.1", port=0, llm_mode="heuristic", hh_client=client,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(action: str, **data: Any) -> dict[str, Any]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/autopilot/{action}",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": runtime.csrf_token},
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.load(response)

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=3) as response:
            html = response.read().decode()
        assert ("разрешена автоматическая отправка" in html) is auto
        assert ("Автоматическая отправка откликов выключена" in html) is not auto
        with pytest.raises(urllib.error.HTTPError) as invalid:
            post("start", run_immediately="false")
        assert invalid.value.code == 400
        first = post("start", queries=["Python"], interval_minutes=15, run_immediately=False)
        assert first["running"] and first["next_run_at"]
        assert post("start", queries=["Go"], interval_minutes=30) == first
        with pytest.raises(urllib.error.HTTPError) as conflict:
            post("run-once")
        assert conflict.value.code == 409
        assert not post("stop")["running"]
        wait_for_exit(runtime.autopilot)
        assert post("stop")["next_run_at"] is None
        client.fetch_vacancies_hydrated.assert_not_called()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
