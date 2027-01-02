"""Регрессионные тесты v1.11.0: OAuth 2.0, OfficialApiSubmitter, AutopilotController, 1-click Antigravity/Codex и Web-мастер."""

from __future__ import annotations

import base64
import io
import json
import re
import threading
import tomllib
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent import __version__
from hh_agent.application.ats_templates import export_adapted_resume_docx
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.domain.errors import HumanInterventionRequired, UncertainSubmissionError
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode
from hh_agent.infrastructure.agent_connect import connect_all_agents, probe_live_mcp
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.hh_oauth import HHOAuthClient, HHOAuthConfig
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import RuntimeSettings, bootstrap_workspace, parse_dotenv_lines
from hh_agent.infrastructure.submitter_hitl import OfficialApiSubmitter
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety import MandateAuthority

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


class _FakeHTTPResp:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers: dict[str, str] = {}

    def read(self, *args: Any) -> bytes:
        _ = args
        return self._raw

    def __enter__(self) -> _FakeHTTPResp:
        return self

    def __exit__(self, *args: Any) -> None:
        _ = args


def test_hh_oauth_2_authorization_exchange_refresh_and_zero_secret_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_path = tmp_path / "hh_token.json"
    cfg = HHOAuthConfig(
        client_id="cid_demo_123",
        client_secret="super_secret_client_value",
        redirect_uri="http://127.0.0.1:8787/api/hh/oauth/callback",
        token_path=token_path,
    )
    oauth = HHOAuthClient(cfg)
    state = oauth.issue_state()
    assert oauth.verify_state(state, state) is True
    assert oauth.verify_state(state, "wrong_state") is False

    url = oauth.build_authorize_url(state)
    assert url.startswith("https://hh.ru/oauth/authorize?")
    assert "client_id=cid_demo_123" in url
    assert f"state={state}" in url

    calls: list[str] = []

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 20.0) -> _FakeHTTPResp:
        _ = timeout
        body = (req.data or b"").decode("utf-8") if isinstance(req.data, (bytes, bytearray)) else ""
        calls.append(body)
        if "grant_type=authorization_code" in body:
            return _FakeHTTPResp(
                {"access_token": "acc_v1_secret", "refresh_token": "ref_v1_secret", "expires_in": 3600}
            )
        if "grant_type=refresh_token" in body:
            return _FakeHTTPResp(
                {"access_token": "acc_v2_secret", "refresh_token": "ref_v2_secret", "expires_in": 7200}
            )
        raise AssertionError(f"Unexpected OAuth body: {body}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)

    tok1 = oauth.exchange_code("auth_code_xyz", now=1000.0)
    assert tok1.access_token == "acc_v1_secret"
    assert token_path.is_file()

    # Действующий токен возвращается без лишнего refresh
    got1, src1 = oauth.get_valid_access_token(now=1500.0)
    assert got1 == "acc_v1_secret" and src1 == "oauth_store"
    assert len(calls) == 1

    # Истёкший токен автоматически обновляется через refresh_token
    got2, src2 = oauth.get_valid_access_token(now=5000.0)
    assert got2 == "acc_v2_secret" and src2 == "oauth_refreshed"
    assert len(calls) == 2

    # status() не раскрывает секреты
    st = oauth.status(now=5100.0)
    dumped = json.dumps(st)
    assert st["connected"] is True
    assert st["oauth_configured"] is True
    assert "super_secret_client_value" not in dumped
    assert "acc_v2_secret" not in dumped
    assert "ref_v2_secret" not in dumped


def test_official_api_submitter_negotiations_and_fail_closed_403_uncertain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    slot = prof.get_slot("res_python_backend")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    policy = ApplicationPolicy()
    llm = LocalHeuristicLLMProvider()
    report = MirrorHHJudge(llm, policy).evaluate(vac, slot, prof)
    draft = CoverLetterGenerator(llm, AntiSlopLinter(policy)).draft(vac, slot, report, prof)

    # По умолчанию (enable_official_submit=False) — fail-closed в HITL
    default_sub = OfficialApiSubmitter(access_token="tok_demo")
    with pytest.raises(HumanInterventionRequired, match="APPLICANT_API_RESTRICTED_USE_HITL_MODE"):
        default_sub.prepare_or_submit(vac, draft, report, approve=True)

    # При явном opt-in и 201 Created — успешная отправка через POST /negotiations
    captured: list[tuple[str, str, str]] = []

    def _ok_urlopen(req: urllib.request.Request, timeout: float = 20.0) -> _FakeHTTPResp:
        _ = timeout
        body = (req.data or b"").decode("utf-8") if isinstance(req.data, (bytes, bytearray)) else ""
        captured.append((req.full_url, req.get_method(), body))
        return _FakeHTTPResp({}, status=201)

    monkeypatch.setattr("urllib.request.urlopen", _ok_urlopen)
    client = OfficialHHApiClient(access_token="tok_live_optin")
    optin_sub = OfficialApiSubmitter(access_token="tok_live_optin", client=client, enable_official_submit=True)
    ok, ref_id = optin_sub.prepare_or_submit(vac, draft, report, approve=True)
    assert ok is True and ref_id == f"hh_api:{vac.vacancy_id}"
    assert captured and captured[0][0] == "https://api.hh.ru/negotiations" and captured[0][1] == "POST"

    # На 403 / test_required — немедленная остановка HumanInterventionRequired без ретраев
    def _forbidden_urlopen(req: urllib.request.Request, timeout: float = 20.0) -> Any:
        _ = (req, timeout)
        err_bytes = json.dumps({"errors": [{"type": "negotiations", "value": "test_required"}]}).encode("utf-8")
        raise urllib.error.HTTPError(
            "https://api.hh.ru/negotiations", 403, "Forbidden", None, io.BytesIO(err_bytes)  # type: ignore[arg-type]
        )

    monkeypatch.setattr("urllib.request.urlopen", _forbidden_urlopen)
    with pytest.raises(HumanInterventionRequired) as exc_403:
        optin_sub.prepare_or_submit(vac, draft, report, approve=True)
    assert exc_403.value.details["error_code"] == "HH_API_TEST_REQUIRED"

    # На сетевом обрыве POST — UncertainSubmissionError
    def _timeout_urlopen(req: urllib.request.Request, timeout: float = 20.0) -> Any:
        _ = (req, timeout)
        raise TimeoutError("read timed out")

    monkeypatch.setattr("urllib.request.urlopen", _timeout_urlopen)
    with pytest.raises(UncertainSubmissionError):
        optin_sub.prepare_or_submit(vac, draft, report, approve=True)


def test_autopilot_controller_run_once_pause_on_403_and_background_stop(tmp_path: Path) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[:2]
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        work_window_start_hour=0,
        work_window_end_hour=24,
    )

    class _FakeHHClient(OfficialHHApiClient):
        def __init__(self, fail_403: bool = False) -> None:
            super().__init__(access_token=None)
            self.fail_403 = fail_403

        def fetch_vacancies_hydrated(self, query: Any, *, detail_limit: int = 12, pre_filter: Any = None) -> list[Any]:
            _ = (query, detail_limit, pre_filter)
            if self.fail_403:
                raise HumanInterventionRequired(
                    reason="HH_API_FORBIDDEN_OR_CAPTCHA:HH_API_FORBIDDEN (HTTP 403)",
                    action_url="https://hh.ru",
                    details={"human_guidance": "Ограничение api.hh.ru — перейдите на ручной ввод."},
                )
            return vacs

    fake_client = _FakeHHClient(fail_403=False)
    ctl = AutopilotController(
        db_path=tmp_path / "ap.db",
        review_dir=tmp_path / "rw",
        get_policy=lambda: policy,
        get_profile=lambda: prof,
        get_settings=lambda: RuntimeSettings(),
        get_hh_client=lambda: fake_client,
        mandate_authority=MandateAuthority(b"k" * 32),
        shared_lock=threading.RLock(),
        llm_mode="heuristic",
    )

    st_ok = ctl.run_once(queries=["Python"], area="1", now=REF_NOW)
    assert st_ok["cycles_completed"] == 1
    assert st_ok["last_processed"] == 2
    assert st_ok["paused_reason"] is None

    # При 403 автопилот мягко ставит себя на паузу с понятной подсказкой
    fake_client.fail_403 = True
    st_paused = ctl.run_once(queries=["Python"], area="1", now=REF_NOW)
    assert st_paused["running"] is False
    assert st_paused["paused_reason"] is not None
    assert "ручной ввод" in (st_paused["paused_guidance"] or "")

    # Старт и мгновенная остановка фонового потока без утечки
    st_run = ctl.start(queries=["Python"], interval_minutes=60, run_immediately=False)
    assert st_run["running"] is True
    st_stop = ctl.stop()
    assert st_stop["running"] is False


def test_connect_all_agents_configures_antigravity_codex_and_live_mcp_probe(tmp_path: Path) -> None:
    # 1. Проверяем bootstrap_workspace автогенерацию HH_AGENT_MCP_TOKEN
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "data" / "fixtures").mkdir(parents=True)
    (ws / "config" / "config.example.toml").write_text((ROOT / "config/config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    (ws / "data/fixtures/candidate_profile.example.json").write_text(
        (ROOT / "data/fixtures/candidate_profile.example.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (ws / ".env.example").write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
    boot = bootstrap_workspace(ws)
    assert boot["env"].startswith("created:")
    env_entries = dict(parse_dotenv_lines((ws / ".env").read_text(encoding="utf-8")))
    assert len(env_entries["HH_AGENT_MCP_TOKEN"]) >= 32

    # 2. Запускаем живой локальный Web+MCP сервер с этим токеном и проверяем connect_all_agents + live probe
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    token = env_entries["HH_AGENT_MCP_TOKEN"]
    srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=prof,
        db_path=tmp_path / "live_mcp.db",
        review_dir=tmp_path / "rw_mcp",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
        auth_token=token,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        mcp_url = f"http://127.0.0.1:{srv.server_address[1]}/mcp"
        ag_cfg = tmp_path / "antigravity" / "mcp_config.json"
        ag_cfg.parent.mkdir(parents=True)
        ag_cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "echo"}}}), encoding="utf-8")

        cx_cfg = tmp_path / "codex" / "config.toml"
        cx_cfg.parent.mkdir(parents=True)
        cx_cfg.write_text('model = "gpt-5"\n', encoding="utf-8")

        res = connect_all_agents(
            mcp_url=mcp_url,
            env_file=ws / ".env",
            workspace_root=ROOT,
            antigravity_config_path=ag_cfg,
            codex_config_path=cx_cfg,
            dry_run=False,
            verify_live=True,
        )
        # Секретный токен никогда не попадает в конфиги или JSON-ответ
        assert token not in json.dumps(res)
        assert token not in ag_cfg.read_text(encoding="utf-8")
        assert token not in cx_cfg.read_text(encoding="utf-8")

        ag_data = json.loads(ag_cfg.read_text(encoding="utf-8"))
        assert "other" in ag_data["mcpServers"]
        assert "hh-agent" in ag_data["mcpServers"]
        assert ag_data["mcpServers"]["hh-agent"]["env"]["HH_AGENT_MCP_URL"] == mcp_url

        cx_data = tomllib.loads(cx_cfg.read_text(encoding="utf-8"))
        assert cx_data["model"] == "gpt-5"
        assert "hh-agent" in cx_data["mcp_servers"]

        assert res["live_probe"]["reachable"] is True
        assert res["live_probe"]["tools_count"] == 28
        assert res["live_probe"]["server_version"] == __version__

        # Идемпотентный повторный вызов Codex не дублирует секцию
        probe2 = probe_live_mcp(mcp_url=mcp_url, env_file=ws / ".env")
        assert probe2["reachable"] is True
        connect_all_agents(
            mcp_url=mcp_url,
            env_file=ws / ".env",
            antigravity_config_path=ag_cfg,
            codex_config_path=cx_cfg,
            verify_live=False,
        )
        assert cx_cfg.read_text(encoding="utf-8").count("[mcp_servers.hh-agent]") == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_web_wizard_upload_docx_oauth_callback_autopilot_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    prof_path = tmp_path / "profile.json"
    srv, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        profile_path=prof_path,
        db_path=tmp_path / "wiz.db",
        review_dir=tmp_path / "rw_wiz",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
        llm_mode="heuristic",
    )
    runtime.oauth_client = HHOAuthClient(
        HHOAuthConfig(
            client_id="cid_web_1",
            client_secret="csec_web_1",
            redirect_uri="http://127.0.0.1:8787/api/hh/oauth/callback",
            token_path=tmp_path / "web_oauth.json",
        )
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        html_body = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert 'id="panel-wizard"' in html_body
        assert 'id="btn-wizard-upload"' in html_body
        assert 'id="btn-oauth-start"' in html_body
        assert 'id="btn-ap-start"' in html_body
        assert 'id="btn-connect-agents"' in html_body
        assert not re.search(r"<script(?![^>]*\bsrc=)", html_body, re.IGNORECASE)

        js_body = urllib.request.urlopen(f"{base}/app.js").read().decode("utf-8")
        assert "innerHTML" not in js_body

        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None
        csrf = m_csrf.group(1)

        # 1. Загрузка .docx файла резюме через /api/profile/upload-file
        pkg = ZeroFabricationResumeAdapter().adapt(vac, prof)
        docx_bytes = export_adapted_resume_docx(pkg, prof, contact_channels=["email"])
        req_up = urllib.request.Request(
            f"{base}/api/profile/upload-file",
            data=json.dumps({"filename": "my_cv.docx", "content_b64": base64.b64encode(docx_bytes).decode("ascii")}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": csrf},
        )
        up_res = json.loads(urllib.request.urlopen(req_up).read().decode("utf-8"))
        assert up_res["imported"] is True
        assert up_res["slots_count"] >= 1
        assert prof_path.is_file()

        # 2. OAuth start -> callback (неверный state -> 400, валидный state -> 200 HTML CSP none)
        start_res = json.loads(urllib.request.urlopen(f"{base}/api/hh/oauth/start").read().decode("utf-8"))
        assert start_res["authorize_url"].startswith("https://hh.ru/oauth/authorize?")
        m_st = re.search(r"state=([^&]+)", start_res["authorize_url"])
        assert m_st is not None
        issued_state = m_st.group(1)

        with pytest.raises(urllib.error.HTTPError) as bad_cb:
            urllib.request.urlopen(f"{base}/api/hh/oauth/callback?code=abc&state=forged")
        assert bad_cb.value.code == 400

        monkeypatch.setattr(
            runtime.oauth_client,
            "exchange_code",
            lambda code: replace(
                runtime.oauth_client.store.load() or __import__("hh_agent.infrastructure.hh_api_adapter", fromlist=["TokenData"]).TokenData("ok_tok"),
                access_token=f"tok_from_{code}",
            ),
        )
        cb_resp = urllib.request.urlopen(f"{base}/api/hh/oauth/callback?code=code42&state={issued_state}")
        assert cb_resp.status == 200
        assert "default-src 'none'" in (cb_resp.headers.get("Content-Security-Policy") or "")
        assert runtime.hh_client.access_token == "tok_from_code42"

        # 3. Web /api/agents/connect в dry_run-режиме
        req_ag = urllib.request.Request(
            f"{base}/api/agents/connect",
            data=json.dumps(
                {
                    "dry_run": True,
                    "verify_live": False,
                    "antigravity_config_path": str(tmp_path / "ag.json"),
                    "codex_config_path": str(tmp_path / "cx.toml"),
                }
            ).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": csrf},
        )
        ag_res = json.loads(urllib.request.urlopen(req_ag).read().decode("utf-8"))
        assert ag_res["antigravity"]["dry_run"] is True
        assert ag_res["codex"]["dry_run"] is True

        # 4. CLI connect-agents --dry-run --no-probe и hh-oauth-status
        assert cli_main(["connect-agents", "--dry-run", "--no-probe", "--antigravity-config", str(tmp_path / "a.json"), "--codex-config", str(tmp_path / "c.toml")]) == 0
        cli_ag = json.loads(capsys.readouterr().out)
        assert cli_ag["antigravity"]["client"] == "antigravity"
        assert cli_ag["codex"]["client"] == "codex"

        assert cli_main(["hh-oauth-status"]) == 0
        cli_oauth = json.loads(capsys.readouterr().out)
        assert "oauth_configured" in cli_oauth
    finally:
        runtime.autopilot.stop()
        srv.shutdown()
        srv.server_close()


def test_gemini4_role_routing_http400_guards_and_no_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    from hh_agent.infrastructure.llm_providers import (
        OpenAICompatibleLLMProvider,
        estimate_gemini4_cost_usd,
        normalize_gemini4_effort,
        resolve_task_route,
    )

    # 1. Защита от HTTP 400: minimal -> low, carbon xhigh -> high
    assert normalize_gemini4_effort("gemini-4-neon", "minimal") == "low"
    assert normalize_gemini4_effort("gemini-4-hydrogen", "none") == "low"
    assert normalize_gemini4_effort("gemini-4-carbon", "xhigh") == "high"
    assert normalize_gemini4_effort("gemini-4-neon", "xhigh") == "xhigh"

    # 2. Ролевой роутинг Neon -> Hydrogen (low/medium) и Carbon (medium)
    assert resolve_task_route("criterion_eval", base_model="gemini-4-neon") == ("gemini-4-hydrogen", "low")
    assert resolve_task_route("chat_reply", base_model="gemini-4-neon") == ("gemini-4-hydrogen", "medium")
    assert resolve_task_route("plan_verify", base_model="gemini-4-hydrogen") == ("gemini-4-neon", "high")
    assert resolve_task_route("deep_analysis", base_model="gemini-4-neon") == ("gemini-4-carbon", "medium")

    # 3. Gemini 4 не получает temperature, но получает response_format=json_object и reasoning_effort=low
    sent_payloads: list[dict[str, Any]] = []

    def _capture_urlopen(req: urllib.request.Request, timeout: float = 30.0) -> _FakeHTTPResp:
        _ = timeout
        body = json.loads((req.data or b"{}").decode("utf-8"))
        sent_payloads.append(body)
        return _FakeHTTPResp(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "yes",
                                    "fact_id": "fact_py_1",
                                    "verbatim_quote": "Python",
                                    "reasoning": "ok",
                                }
                            )
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 5000,
                    "completion_tokens": 200,
                    "prompt_tokens_details": {"cached_tokens": 4500},
                },
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", _capture_urlopen)
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    slot = prof.get_slot("res_python_backend")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    reqs = LocalHeuristicLLMProvider().extract_requirements(vac)
    qual_req = next(r for r in reqs if r.min_years is None)

    prov = OpenAICompatibleLLMProvider(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key="demo_key",
        model="gemini-4-neon",
        ru_cloud_only=False,
        allow_private_url=False,
        reasoning_effort="minimal",
    )
    prov.evaluate_criterion(qual_req, prof.facts_for_slot(slot), slot, prof)
    assert len(sent_payloads) == 1
    p0 = sent_payloads[0]
    assert p0["model"] == "gemini-4-hydrogen"
    assert p0["reasoning_effort"] == "low"
    assert "temperature" not in p0
    assert p0["response_format"] == {"type": "json_object"}
    # Статичный префикс (Факты профиля) идёт строго ПЕРЕД переменным критерием для Implicit Prefix Caching
    user_msg = str(p0["messages"][1]["content"])
    assert user_msg.index("Факты профиля:") < user_msg.index("Критерий:")

    # 4. Учёт стоимости с 95% скидкой за кэшированный префикс
    summary = prov.usage_summary()
    assert summary["calls_sent"] == 1
    assert summary["cached_tokens"] == 4500
    assert summary["by_model"] == {"gemini-4-hydrogen": 1}
    expected_cost = estimate_gemini4_cost_usd(
        "gemini-4-hydrogen", prompt_tokens=5000, completion_tokens=200, cached_tokens=4500
    )
    assert summary["estimated_cost_usd"] == expected_cost
    assert expected_cost < estimate_gemini4_cost_usd("gemini-4-neon", prompt_tokens=5000, completion_tokens=200)


def test_gemini4_stop_after_two_consecutive_failures_saves_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    from hh_agent.infrastructure.llm_providers import OpenAICompatibleLLMProvider

    http_attempts = 0

    def _fail_401(req: urllib.request.Request, timeout: float = 30.0) -> Any:
        nonlocal http_attempts
        _ = (req, timeout)
        http_attempts += 1
        raise urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            401,
            "Unauthorized",
            None,  # type: ignore[arg-type]
            io.BytesIO(b'{"error":"invalid_key"}'),
        )

    monkeypatch.setattr("urllib.request.urlopen", _fail_401)
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    slot = prof.get_slot("res_python_backend")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    reqs = [r for r in LocalHeuristicLLMProvider().extract_requirements(vac) if r.min_years is None]
    target_req = reqs[0]

    prov = OpenAICompatibleLLMProvider(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        api_key="bad_key",
        model="gemini-4-hydrogen",
        ru_cloud_only=False,
        allow_private_url=False,
        max_retries=2,
        max_consecutive_failures=2,
    )
    # 5 вызовов подряд: только 2 HTTP-попытки (401 не ретраится), затем мгновенный локальный fallback без сети
    for _ in range(5):
        ev = prov.evaluate_criterion(target_req, prof.facts_for_slot(slot), slot, prof)
        assert ev.criterion_id == target_req.criterion_id

    assert http_attempts == 2
    st = prov.usage_summary()
    assert st["quota_guard_tripped"] is True
    assert st["fallback_hits"] == 5
    prov.reset_failure_streak()
    assert prov.usage_summary()["quota_guard_tripped"] is False

