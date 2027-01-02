"""Локальная панель управления, API для работы с откликами и сервер MCP."""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import traceback
import webbrowser
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, unquote, urlsplit

from hh_agent import __version__
from hh_agent.application.ats_templates import (
    build_application_submission_bundle,
    export_adapted_resume_docx,
    export_adapted_resume_json_resume,
    export_adapted_resume_latex,
    preview_llm_payload,
    verify_ats_roundtrip,
)
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.claim_verifier import ClaimVerifier, OutputLeakGuard
from hh_agent.application.draft_review import approval_revision, batch_reviewer
from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.fact_coach import audit_fact_ledger_star_car
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.ghost_jobs import detect_repost
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.interview_prep import InterviewPrepEngine, MockInterviewQuestion
from hh_agent.application.market_intelligence import (
    compare_offers,
    compute_employer_responsiveness,
    compute_funnel_pulse,
    compute_salary_quartiles,
)
from hh_agent.application.monetization import (
    DOSSIER_CSP,
    build_consultant_client_dossier_html,
    build_monetization_overview,
)
from hh_agent.application.offer_stage import ContractCompanion, SalaryGapAnalyzer, generate_negotiation_draft
from hh_agent.application.online_quota import ActionableRecourseEngine
from hh_agent.application.precision_strategy import (
    FunnelDiagnosticsEngine,
    PrecisionPortfolioPlanner,
    SearchRegime,
)
from hh_agent.application.radar_tools import TelegramVacancyParser, VacancyRedFlagDetector
from hh_agent.application.reply_watch import ReplyClassifier
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from hh_agent.application.search_lab import compare_search
from hh_agent.application.search_review import calendar_entry, compare_stages, mark_overlaps, meeting_values
from hh_agent.application.skill_graph import analyze_career_gap
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.errors import (
    AlreadyRunningError,
    DraftChangedError,
    HHAgentError,
    HumanInterventionRequired,
    IllegalStateTransitionError,
    MandateError,
    SecurityViolationError,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    ChatQuestion,
    SearchQuerySpec,
    utc_now,
)
from hh_agent.domain.state_machine import ALLOWED_TRANSITIONS, ApplicationStateMachine
from hh_agent.infrastructure.agent_connect import connect_all_agents
from hh_agent.infrastructure.autopilot import AutopilotController
from hh_agent.infrastructure.backup import export_workspace_backup
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.interview import saved_interview
from hh_agent.infrastructure.loaders import load_vacancies
from hh_agent.infrastructure.runtime_config import build_llm_provider
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.safety import safe_slug

from .attestation_export import render_sarif_json
from .mcp_http import (
    AgentHTTPHandler,
    handle_mcp_http_delete,
    handle_mcp_http_post,
    is_host_allowed,
    is_loopback_host,
    is_origin_allowed,
    safe_equal_str,
    sanitize_http_header,
)
from .protocol_2027 import build_a2a_agent_card
from .web.jd_ingest import (
    _HH_VAC_URL_RE as _HH_VAC_URL_RE,
)
from .web.jd_ingest import (
    _RESUME_EXTS as _RESUME_EXTS,
)
from .web.jd_ingest import (
    _build_jd_vacancy as _build_jd_vacancy,
)
from .web.jd_ingest import (
    _clarification as _clarification,
)
from .web.jd_ingest import (
    _match_application_bundle_route as _match_application_bundle_route,
)
from .web.jd_ingest import (
    _match_ats_verify_route as _match_ats_verify_route,
)
from .web.jd_ingest import (
    _match_resume_export_route as _match_resume_export_route,
)
from .web.runtime import (
    _ALLOWED_OUTCOMES as _ALLOWED_OUTCOMES,
)
from .web.runtime import (
    _MAX_FEED_UPLOAD_BYTES as _MAX_FEED_UPLOAD_BYTES,
)
from .web.runtime import (
    _MAX_WEB_FEED_PROCESS as _MAX_WEB_FEED_PROCESS,
)
from .web.runtime import (
    _DashboardRuntime as _DashboardRuntime,
)
from .web.runtime import (
    _json_default as _json_default,
)
from .web.runtime import (
    _resolve_fixture_path as _resolve_fixture_path,
)
from .web.ui_assets import (
    _CSP_HEADER as _CSP_HEADER,
)
from .web.ui_assets import (
    _DASHBOARD_CSS as _DASHBOARD_CSS,
)
from .web.ui_assets import (
    _DASHBOARD_JS as _DASHBOARD_JS,
)
from .web.ui_assets import (
    _render_dashboard_html as _render_dashboard_html,
)

_MAX_BODY_BYTES: Final = 8 * 1024 * 1024


def _make_handler(
    runtime: _DashboardRuntime,
    *,
    auth_token: str | None,
    allowed_origins: tuple[str, ...],
    allowed_hosts: tuple[str, ...],
    mcp_sessions: dict[str, float],
) -> type[BaseHTTPRequestHandler]:
    class _WebHandler(AgentHTTPHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[hh-agent-web] {self.address_string()} {format % args}\n")

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for k, v in extra_headers.items():
                    safe_k, safe_v = sanitize_http_header(k, v)
                    self.send_header(
                        safe_k.replace("\r", "").replace("\n", ""),
                        safe_v.replace("\r", "").replace("\n", ""),
                    )
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8", extra_headers)

        def _check_host(self) -> bool:
            if is_host_allowed(self.headers.get("Host"), allowed_hosts):
                return True
            self._send_json(421, {"error": "Misdirected Request"})
            return False

        def _check_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None or is_origin_allowed(origin, allowed_origins):
                return True
            self._send_json(403, {"error": f"Origin not allowed: {origin}"})
            return False

        def _check_auth(self) -> bool:
            if not auth_token:
                return True
            header = self.headers.get("Authorization") or ""
            if safe_equal_str(header, f"Bearer {auth_token}"):
                return True
            self._send_json(401, {"error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
            return False

        def _check_csrf(self) -> bool:
            token = self.headers.get("X-HH-Agent-CSRF") or ""
            if safe_equal_str(token, runtime.csrf_token):
                return True
            self._send_json(403, {"error": "Invalid or missing X-HH-Agent-CSRF header"})
            return False

        def _read_json_body(self) -> dict[str, Any] | None:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(400, {"error": "Missing Content-Length"})
                return None
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length < 0:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return None
            if length > _MAX_BODY_BYTES:
                self._send_json(413, {"error": "Payload too large"})
                return None
            try:
                parsed = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"Invalid JSON: {exc}"})
                return None
            if not isinstance(parsed, dict):
                self._send_json(400, {"error": "JSON body must be an object"})
                return None
            return parsed

        def _agent_settings(self, *, preview: bool) -> dict[str, Any]:
            addr = self.server.server_address
            if not isinstance(addr, tuple) or not is_loopback_host(str(addr[0])):
                return {
                    "host_setup_required": True,
                    "command": "hh-agent connect-agents --url http://127.0.0.1:8787/mcp --env-file .env",
                    "note": "Для Docker выполните команду на хосте из папки проекта. Для VPS укажите свой HTTPS URL.",
                }
            return connect_all_agents(
                mcp_url=f"http://127.0.0.1:{int(addr[1])}/mcp", workspace_root=Path.cwd(),
                dry_run=preview, verify_live=not preview,
            )

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": "hh-agent-web",
                        "version": __version__,
                        "mcp_enabled": runtime.enable_mcp,
                        "auth_required": bool(auth_token),
                        "read_only_mcp": True,
                    },
                )
                return
            if path == "/mcp" and runtime.enable_mcp:
                self._send_json(405, {"error": "Method Not Allowed"}, {"Allow": "POST, DELETE"})
                return
            if path == "/":
                page = _render_dashboard_html(
                    runtime.csrf_token, mcp_enabled=runtime.enable_mcp,
                    automatic_submission=AutopilotController.automatic_submission_configured(runtime.policy),
                )
                self._send_bytes(
                    200,
                    page.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": _CSP_HEADER},
                )
                return
            if path == "/styles.css":
                self._send_bytes(200, _DASHBOARD_CSS.encode("utf-8"), "text/css; charset=utf-8")
                return
            if path == "/app.js":
                self._send_bytes(200, _DASHBOARD_JS.encode("utf-8"), "application/javascript; charset=utf-8")
                return
            if path == "/.well-known/agent.json" and runtime.enable_mcp:
                if not self._check_origin():
                    return
                self._send_json(200, build_a2a_agent_card(runtime.profile, runtime.policy))
                return
            if path.startswith("/api/applications/") and path.endswith("/history"):
                if not self._check_origin() or not self._check_auth():
                    return
                vid = unquote(path[len("/api/applications/") : -len("/history")]).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    if not vid or repo.get_application(vid) is None:
                        self._send_json(404, {"error": "Карточка не найдена."})
                        return
                    self._send_json(200, repo.vacancy_history(vid))
                return
            if path == "/api/state":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.get_state())
                return
            if path == "/api/clarifications":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    items = repo.list_clarifications()
                self._send_json(200, {"items": items})
                return
            if path == "/api/export/csv":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, tempfile.TemporaryDirectory() as tmp_dir, SQLiteStateRepository(runtime.db_path) as repo:
                    csv_path = Path(tmp_dir) / "funnel.csv"
                    repo.export_funnel_csv(csv_path)
                    csv_bytes = csv_path.read_bytes()
                self._send_bytes(
                    200,
                    csv_bytes,
                    "text/csv; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="hh_agent_funnel.csv"'},
                )
                return
            if path == "/api/export/sarif":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    funnel = repo.get_funnel_stats()
                findings = UnifiedProfileAuditor(ResumeFreshnessScheduler()).audit(runtime.profile)
                diagnostics = FunnelDiagnosticsEngine().diagnose(funnel.get("by_state", {}))
                sarif_text = render_sarif_json(
                    profile_findings=findings,
                    diagnostics=diagnostics,
                    tool_version=__version__,
                )
                self._send_bytes(
                    200,
                    sarif_text.encode("utf-8"),
                    "application/sarif+json; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="hh_agent_audit.sarif.json"'},
                )
                return
            if path == "/api/market-pulse":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vacs = repo.list_vacancies(limit=100)
                    records = repo.list_applications()
                target = next((s.desired_salary_rub for s in runtime.profile.resume_slots if s.desired_salary_rub), None)
                resp_pairs = [
                    (r.submitted_at or r.created_at, r.updated_at if r.state in {ApplicationState.VIEWED, ApplicationState.CHAT_AI_FOLLOWUP, ApplicationState.INVITED, ApplicationState.REJECTED} else None)
                    for r in records
                    if r.submitted_at is not None
                ]
                self._send_json(
                    200,
                    {
                        "salary_quartiles": compute_salary_quartiles(vacs, candidate_target_rub=target),
                        "funnel_pulse": compute_funnel_pulse(records, days=30),
                        "employer_responsiveness": compute_employer_responsiveness(resp_pairs),
                    },
                )
                return
            if path == "/api/workspace/backup":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, tempfile.TemporaryDirectory(prefix="hh-web-bk-") as tmp_dir:
                    out_zip = Path(tmp_dir) / "hh_agent_backup.zip"
                    export_workspace_backup(runtime.db_path, out_zip, profile_path=runtime.profile_path)
                    zip_bytes = out_zip.read_bytes()
                self._send_bytes(
                    200,
                    zip_bytes,
                    "application/zip",
                    {
                        "Content-Disposition": 'attachment; filename="hh_agent_backup.zip"',
                        "Cache-Control": "no-store",
                    },
                )
                return
            if path == "/api/readiness-2027":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.get_readiness_2027(), {"Cache-Control": "no-store"})
                return
            if path == "/api/export/oversight-log":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(
                    200,
                    runtime.export_oversight_log(),
                    {
                        "Cache-Control": "no-store",
                        "Content-Disposition": 'attachment; filename="hh_agent_oversight_log.json"',
                    },
                )
                return
            if path == "/api/monetization/overview":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, build_monetization_overview(), {"Cache-Control": "no-store"})
                return
            if path.startswith("/api/consultant-dossier/"):
                if not self._check_origin() or not self._check_auth():
                    return
                vid = unquote(path[len("/api/consultant-dossier/") :]).strip()
                if not vid:
                    self._send_json(400, {"error": "vacancy_id is required"})
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=False)
                brand = str((params.get("brand") or ["hh-agent Career Advisory"])[0]).strip()[:80]
                note = str((params.get("note") or [""])[0]).strip()[:400]
                preview = (params.get("preview") or ["0"])[0] == "1"
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    prof_snap = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                doc_html, _meta = build_consultant_client_dossier_html(
                    vac,
                    prof_snap,
                    brand_name=brand or "hh-agent Career Advisory",
                    consultant_note=note,
                )
                disp = "inline" if preview else f'attachment; filename="dossier_{safe_slug(vid, "id")}.html"'
                self._send_bytes(
                    200,
                    doc_html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {
                        "Content-Security-Policy": DOSSIER_CSP,
                        "Content-Disposition": disp,
                        "Cache-Control": "no-store",
                    },
                )
                return
            bundle_vid = _match_application_bundle_route(path)
            if bundle_vid is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = params["channels"][0].split(",") if "channels" in params else None
                vid = unquote(bundle_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    rec = repo.get_application(vid)
                    profile = runtime.profile
                if vac is None or rec is None:
                    self._send_json(404, {"error": f"Application not found: {vid}"})
                    return
                try:
                    zip_bytes, _ = build_application_submission_bundle(rec, vac, profile, contact_channels=channels)
                except DraftChangedError as exc:
                    self._send_json(409, {"error": str(exc)})
                    return
                filename = f"bundle_{safe_slug(vid, 'id')}.zip"
                self._send_bytes(
                    200,
                    zip_bytes,
                    "application/zip",
                    {
                        "Content-Disposition": f'attachment; filename="{filename}"',
                        "Cache-Control": "no-store",
                    },
                )
                return
            if path == "/api/profile/snapshots":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, {"snapshots": runtime.list_snapshots()}, {"Cache-Control": "no-store"})
                return
            ats_ver_vid = _match_ats_verify_route(path)
            if ats_ver_vid is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = [c for c in params["channels"][0].split(",") if c] if "channels" in params else None
                vid = unquote(ats_ver_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    prof_snap = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                pkg = ZeroFabricationResumeAdapter().adapt(vac, prof_snap, contact_channels=channels)
                self._send_json(
                    200,
                    verify_ats_roundtrip(pkg, prof_snap, contact_channels=channels),
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/story-bank":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    records = repo.list_applications()
                    prof_snap = runtime.profile
                bank = StoryBank()
                bank.extract_from_applications(records, prof_snap, require_verified=False)
                self._send_json(
                    200,
                    {"stories": [s.to_dict() for s in bank.stories], "draft_only": True},
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/ghost-jobs/scan":
                if not self._check_origin() or not self._check_auth():
                    return
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vacs = repo.list_vacancies(limit=500)
                now = utc_now()
                reports = [detect_repost(v, vacs, now=now).to_dict() for v in vacs]
                self._send_json(
                    200,
                    {
                        "scanned": len(reports),
                        "flagged": sum(1 for r in reports if r["advisory_flags"]),
                        "advisory_only": True,
                        "reports": reports,
                    },
                    {"Cache-Control": "no-store"},
                )
                return
            if path == "/api/hh/oauth/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.oauth_client.status(env_token=runtime.settings.hh_access_token))
                return
            if path == "/api/hh/oauth/start":
                if not self._check_origin() or not self._check_auth():
                    return
                if not runtime.oauth_client.config.is_configured:
                    self._send_json(
                        400,
                        {
                            "error": (
                                "OAuth 2.0 не настроен: укажите HH_CLIENT_ID и HH_CLIENT_SECRET в локальном .env "
                                "(или используйте ручной ввод вакансий / Telegram)."
                            )
                        },
                    )
                    return
                state = runtime.oauth_client.issue_state()
                with runtime.lock:
                    runtime._oauth_states.add(state)
                self._send_json(
                    200,
                    {
                        "authorize_url": runtime.oauth_client.build_authorize_url(state),
                        "redirect_uri": runtime.oauth_client.config.redirect_uri,
                    },
                )
                return
            if path == "/api/hh/oauth/callback":
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                code = (params.get("code") or [""])[0].strip()
                state = (params.get("state") or [""])[0].strip()
                err = (params.get("error") or [""])[0].strip()
                if err:
                    self._send_json(400, {"error": f"OAuth hh.ru отклонён: {err}"})
                    return
                matched_state: str | None = None
                with runtime.lock:
                    for expected in list(runtime._oauth_states):
                        if runtime.oauth_client.verify_state(expected, state):
                            matched_state = expected
                            runtime._oauth_states.discard(expected)
                            break
                if matched_state is None or not code:
                    self._send_json(400, {"error": "Недействительный или устаревший OAuth state/code"})
                    return
                try:
                    tok = runtime.oauth_client.exchange_code(code)
                    runtime.hh_client.access_token = tok.access_token
                except RuntimeError as exc:
                    self._send_json(502, {"error": str(exc)})
                    return
                ok_html = (
                    "<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
                    "<title>hh-agent OAuth</title></head><body>"
                    "<h1>Аккаунт hh.ru успешно подключён</h1>"
                    "<p>Токен сохранён локально. Вы можете закрыть эту вкладку и вернуться в панель hh-agent.</p>"
                    "</body></html>"
                )
                self._send_bytes(
                    200,
                    ok_html.encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Content-Security-Policy": "default-src 'none'; base-uri 'none'"},
                )
                return
            if path == "/api/backup/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.backups.status() if runtime.backups else {"state": "disabled"})
                return
            if path == "/api/inbox/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.inbox.status() if runtime.inbox else {"state": "disabled"})
                return
            if path == "/api/autopilot/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, runtime.autopilot.status())
                return
            if path == "/api/agents/status":
                if not self._check_origin() or not self._check_auth():
                    return
                self._send_json(200, self._agent_settings(preview=True))
                return
            resume_route = _match_resume_export_route(path)
            if resume_route is not None:
                if not self._check_origin() or not self._check_auth():
                    return
                resume_ext, resume_vid = resume_route
                params = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                channels = params["channels"][0].split(",") if "channels" in params else None
                vid = unquote(resume_vid).strip()
                with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                    vac = repo.get_vacancy(vid)
                    profile = runtime.profile
                if vac is None:
                    self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                    return
                pkg = ZeroFabricationResumeAdapter().adapt(vac, profile, contact_channels=channels)
                if resume_ext == "html":
                    self._send_bytes(
                        200,
                        pkg.single_column_html.encode("utf-8"),
                        "text/html; charset=utf-8",
                        {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"},
                    )
                    return
                filename = f"resume_{safe_slug(vid, 'id')}.{resume_ext}"
                headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
                if resume_ext == "docx":
                    docx_bytes = export_adapted_resume_docx(pkg, profile, contact_channels=channels)
                    self._send_bytes(
                        200,
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers,
                    )
                elif resume_ext == "tex":
                    tex = export_adapted_resume_latex(pkg, profile, contact_channels=channels)
                    self._send_bytes(200, tex.encode("utf-8"), "application/x-tex; charset=utf-8", headers)
                else:
                    jr = export_adapted_resume_json_resume(pkg, profile, contact_channels=channels)
                    self._send_json(200, jr, headers)
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                status, payload = handle_mcp_http_delete(self.headers.get("Mcp-Session-Id"), mcp_sessions)
                if payload is None:
                    self._send_bytes(status, b"", "application/json")
                else:
                    self._send_json(status, payload)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/mcp" and runtime.enable_mcp:
                if not self._check_origin() or not self._check_auth():
                    return
                status, payload, headers = handle_mcp_http_post(
                    runtime.mcp_registry,
                    raw_content_length=self.headers.get("Content-Length"),
                    rfile=self.rfile,
                    session_id=self.headers.get("Mcp-Session-Id"),
                    sessions=mcp_sessions,
                    max_body_bytes=_MAX_BODY_BYTES,
                )
                if payload is None:
                    self._send_bytes(status, b"", "application/json", headers)
                else:
                    self._send_json(status, payload, headers)
                return

            if not path.startswith("/api/"):
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_origin() or not self._check_auth() or not self._check_csrf():
                return

            body = self._read_json_body()
            if body is None:
                return

            try:
                if path == "/api/funnel/compare":
                    self._send_json(200, {"stages": compare_stages(body.get("samples", []))})
                    return
                if path == "/api/meetings":
                    action = body.get("action")
                    if action not in ("list", "save", "delete"):
                        raise ValueError("Выберите действие со встречей.")
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        if action != "list":
                            mid, rev = body.get("id", 0), body.get("revision", 0)
                            if (any(type(n) is not int or not 0 <= n < 2**63 for n in (mid, rev))
                                    or bool(mid) != bool(rev) or (action == "delete" and not mid)):
                                raise ValueError("Проверьте номер встречи и версию.")
                            values = meeting_values(body) if action == "save" else None
                            repo.save_meeting(str(body.get("vacancy_id", "")), values, mid, rev)
                        meetings = repo.list_meetings()
                    mark_overlaps(meetings)
                    for meeting in meetings:
                        meeting["calendar"] = calendar_entry(meeting, utc_now())
                        meeting.pop("uid")
                    self._send_json(200, {"meetings": meetings})
                    return
                if path == "/api/demo/seed":
                    vac_file = _resolve_fixture_path("sample_vacancies_osint.json")
                    vacs = load_vacancies(vac_file)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        results = runtime._build_pipeline(repo, demo=True).run_batch(vacs, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "count": len(results),
                            "results": [
                                {
                                    "vacancy_id": r.vacancy_id,
                                    "title": r.title,
                                    "state": r.state.value,
                                    "tier1_score": r.tier1_score,
                                    "judge_score": r.judge_score,
                                    "reason": r.reason,
                                }
                                for r in results
                            ],
                        },
                    )
                    return

                if path == "/api/ingest/telegram":
                    raw_text = str(body.get("raw_text") or "").strip()
                    channel = str(body.get("channel") or "@tg_jobs")
                    if not raw_text:
                        self._send_json(400, {"error": "raw_text is required"})
                        return
                    parsed_tg = TelegramVacancyParser().parse_raw_post(raw_text, channel=channel)
                    rf = VacancyRedFlagDetector().analyze(parsed_tg.vacancy)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        res = runtime._build_pipeline(repo).process_vacancy(parsed_tg.vacancy, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": res.vacancy_id,
                            "title": res.title,
                            "state": res.state.value,
                            "reason": res.reason,
                            "tier1_score": res.tier1_score,
                            "judge_score": res.judge_score,
                            "red_flags": dataclasses.asdict(rf),
                        },
                    )
                    return

                if path == "/api/career-gap":
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                    report = analyze_career_gap(runtime.profile, vacs)
                    self._send_json(200, dataclasses.asdict(report))
                    return

                if path == "/api/scorecard":
                    relocation = bool(body.get("relocation_ready", False))
                    ids_filter = {str(x) for x in (body.get("vacancy_ids") or []) if str(x).strip()}
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                    if ids_filter:
                        vacs = [v for v in vacs if v.vacancy_id in ids_filter]
                    self._send_json(200, compare_offers(vacs, runtime.profile, relocation_ready=relocation))
                    return

                if path == "/api/prompt-preview":
                    raw_text = str(body.get("text") or "")
                    self._send_json(200, preview_llm_payload(raw_text, runtime.profile))
                    return

                if path == "/api/ingest/batch":
                    raw_batch = str(body.get("raw_batch") or "").strip()
                    channel = str(body.get("channel") or "@batch_jobs")
                    if not raw_batch:
                        self._send_json(400, {"error": "raw_batch is required"})
                        return
                    chunks = [c.strip() for c in raw_batch.split("\n---\n") if c.strip()][:25]
                    parser = TelegramVacancyParser()
                    parsed_vacs = [parser.parse_raw_post(ch, channel=channel).vacancy for ch in chunks]
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        runtime._build_pipeline(repo).run_batch(parsed_vacs, runtime.profile)
                    self._send_json(200, compare_offers(parsed_vacs, runtime.profile))
                    return

                if path == "/api/ingest/jd":
                    jd_vac = _build_jd_vacancy(body)
                    rf = VacancyRedFlagDetector().analyze(jd_vac)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        res = runtime._build_pipeline(repo).process_vacancy(jd_vac, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": res.vacancy_id,
                            "title": res.title,
                            "state": res.state.value,
                            "reason": res.reason,
                            "tier1_score": res.tier1_score,
                            "judge_score": res.judge_score,
                            "red_flags": dataclasses.asdict(rf),
                        },
                    )
                    return

                if path == "/api/ingest/hh-live":
                    if not runtime.hh_client.access_token:
                        self._send_json(403, {"error": "Не настроен доступ к API hh.ru. Вставьте разрешённый текст вакансии вручную."})
                        return
                    query_text = str(body.get("query") or "Python").strip()
                    area = str(body.get("area") or "").strip() or None
                    per_page = max(1, min(50, int(body.get("per_page", 5))))
                    hydrate_limit = max(0, min(20, int(body.get("hydrate_limit", 3))))
                    vacs = runtime.hh_client.fetch_vacancies_hydrated(
                        SearchQuerySpec(text=query_text, area=area, per_page=per_page),
                        detail_limit=hydrate_limit,
                    )
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        results = runtime._build_pipeline(repo).run_batch(vacs, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "count": len(results),
                            "results": [
                                {
                                    "vacancy_id": r.vacancy_id,
                                    "title": r.title,
                                    "employer_name": r.employer_name,
                                    "state": r.state.value,
                                    "tier1_score": r.tier1_score,
                                    "judge_score": r.judge_score,
                                    "reason": r.reason,
                                }
                                for r in results
                            ],
                        },
                    )
                    return

                if path in {"/api/plan-day", "/api/search-lab"}:
                    regime_raw = str(body.get("regime") or SearchRegime.CORE_PRECISION.value).strip()
                    regime = SearchRegime(regime_raw)
                    active_interviews = max(0, int(body.get("active_interviews_week", 0)))
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vacs = repo.list_vacancies(limit=100)
                        profile = runtime.profile
                        records = {r.vacancy_id: r for r in repo.list_applications()}
                        pending = sum(
                            r.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION}
                            for r in records.values()
                        )
                        inspect_draft = batch_reviewer(profile)
                        blocked: dict[str, str] = {}
                        scores: dict[str, float] = {}
                        for vacancy in vacs:
                            vid = vacancy.vacancy_id
                            record = records.get(vid)
                            if not record:
                                blocked[vid] = "NOT_REVIEWED"
                            elif record.state not in {ApplicationState.AWAITING_APPROVAL, ApplicationState.APPROVED}:
                                blocked[vid] = record.pause_reason or record.state.value
                            elif record.judge_score is None or inspect_draft(record)["status"] != "ready":
                                blocked[vid] = "REVIEW_REQUIRED"
                            else:
                                scores[vid] = record.judge_score
                    if path == "/api/search-lab":
                        ready = [v for v in vacs if v.vacancy_id in scores]
                        comparison = compare_search(ready, profile, runtime.policy)
                        comparison["titles"] = {v.vacancy_id: v.title for v in ready}
                        self._send_json(200, comparison)
                        return
                    plan = PrecisionPortfolioPlanner().build_daily_plan(
                        vacs, profile, excluded=blocked, judge_scores=scores,
                        regime=regime,
                        active_interviews_week=active_interviews,
                        active_pending_reviews=int(body.get("active_pending_reviews", pending)),
                    )
                    self._send_json(200, dataclasses.asdict(plan))
                    return

                if path == "/api/recourse":
                    vid = str(body.get("vacancy_id") or "").strip()
                    target_score = float(body.get("target_score", 0.75))
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                    if vac is None:
                        self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                        return
                    rec_out = ActionableRecourseEngine().find_recourse(
                        vac, runtime.profile, target_score=target_score
                    )
                    self._send_json(200, dataclasses.asdict(rec_out))
                    return

                if path in {"/api/prep/pack", "/api/prep/evaluate"}:
                    vid = str(body.get("vacancy_id") or "").strip()
                    role = str(body.get("interview_role", "technical"))
                    qid = str(body.get("question_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        profile = runtime.profile
                        if vid:
                            trace: list[dict[str, object]] = []
                            pack = saved_interview(repo, profile, vid, role, trace=trace)
                            if path == "/api/prep/pack":
                                self._send_json(200, {**dataclasses.asdict(pack), "trace": trace})
                                return
                            if "revision" in body and pack.revision != body["revision"]:
                                raise DraftChangedError("Профиль или вопросы изменились. Обновите план подготовки.")
                            question_obj = next((q for q in pack.mock_questions if q.question_id == qid), None)
                            if question_obj is None:
                                raise ValueError("Выберите вопрос из текущего плана подготовки.")
                        else:
                            if path == "/api/prep/pack" or not body.get("question"):
                                raise ValueError("Сначала выберите вакансию.")
                            question_obj = MockInterviewQuestion(
                                qid or "q_custom", "technical", str(body.get("topic") or ""),
                                str(body["question"]), (), (),
                            )
                    answer_text = body.get("answer_text")
                    if not isinstance(answer_text, str) or not answer_text.strip():
                        raise ValueError("Введите ответ для тренировки.")
                    eval_res = InterviewPrepEngine().evaluate_mock_answer(
                        question_obj, answer_text, profile, slot=profile.get_slot(pack.resume_id) if vid else None,
                    )
                    self._send_json(200, eval_res)
                    return

                if path == "/api/clarifications":
                    action = str(body.get("action") or "add").strip().lower()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        if action == "revoke":
                            cid = str(body.get("clarification_id") or "").strip()
                            ok = repo.revoke_clarification(cid)
                            self._send_json(200, {"revoked": ok, "clarification_id": cid})
                            return
                        q_pat = str(body.get("question_pattern") or "").strip()
                        ans = str(body.get("answer_text") or "").strip()
                        if not q_pat or not ans:
                            self._send_json(400, {"error": "question_pattern and answer_text are required"})
                            return
                        cid = repo.add_clarification(q_pat, ans, source="web_ui")
                    self._send_json(200, {"clarification_id": cid})
                    return

                if path in {"/api/profile/preview", "/api/profile/import"}:
                    result = runtime.import_profile(body, preview=path.endswith("/preview"))
                    self._send_json(200, result, {"Cache-Control": "no-store"})
                    return

                if path in {"/api/profile/merge-preview", "/api/profile/merge"}:
                    merge_out = runtime.merge_profile(body, preview=path.endswith("-preview"))
                    self._send_json(200, merge_out, {"Cache-Control": "no-store"})
                    return

                if path == "/api/profile/coach-facts":
                    vid_opt = str(body.get("vacancy_id") or "").strip()
                    target_vac = None
                    if vid_opt:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            target_vac = repo.get_vacancy(vid_opt)
                        if target_vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid_opt}"})
                            return
                    with runtime.lock:
                        prof_cur = runtime.profile
                    self._send_json(200, audit_fact_ledger_star_car(prof_cur, target_vac), {"Cache-Control": "no-store"})
                    return

                if path == "/api/profile/rollback":
                    sid = str(body.get("snapshot_id") or "").strip()
                    if not sid:
                        self._send_json(400, {"error": "snapshot_id is required"})
                        return
                    self._send_json(200, runtime.rollback_profile(sid), {"Cache-Control": "no-store"})
                    return

                if path.startswith("/api/applications/") and path.endswith("/approve"):
                    vid = unquote(path[len("/api/applications/") : -len("/approve")]).strip()
                    if body.get("approve_only", True) is not True:
                        self._send_json(400, {"error": "После ручной отправки используйте confirm-sent."})
                        return
                    revision = body.get("revision")
                    if not isinstance(revision, str) or not revision:
                        self._send_json(428, {"error": "Обновите очередь и передайте версию проверенного письма."})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        updated = runtime._build_pipeline(repo).approve_draft(
                            vid, profile=runtime.profile, expected_revision=revision,
                        )
                    self._send_json(200, {
                        "vacancy_id": updated.vacancy_id, "state": updated.state.value,
                        "approval_revision": approval_revision(updated),
                    })
                    return

                if path.startswith("/api/applications/") and path.endswith("/recheck"):
                    vid = unquote(path[len("/api/applications/") : -len("/recheck")]).strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        item = runtime._build_pipeline(repo).recheck(
                            vid, runtime.profile, requirement=str(body.get("requirement") or ""),
                        )
                    self._send_json(200, {"state": item.state.value, "reason": item.reason})
                    return

                if path.startswith("/api/applications/") and path.endswith(("/confirm-sent", "/revoke")):
                    encoded, action = path[len("/api/applications/"):].rsplit("/", 1)
                    vid = unquote(encoded).strip()
                    receipt = body.get("approval_revision")
                    if not isinstance(receipt, str) or not receipt:
                        self._send_json(428, {"error": "Нужна актуальная версия одобрения. Обновите очередь."})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        pipeline = runtime._build_pipeline(repo)
                        if action == "revoke":
                            result_record = pipeline.revoke_approval(vid, expected_revision=receipt)
                        else:
                            result_record = pipeline.confirm_submitted(vid, expected_revision=receipt)
                    self._send_json(200, {"vacancy_id": result_record.vacancy_id, "state": result_record.state.value})
                    return

                if path.startswith("/api/applications/") and path.endswith("/redraft"):
                    vid = unquote(path[len("/api/applications/") : -len("/redraft")]).strip()
                    req_style = str(body.get("letter_style") or "").strip() or None
                    reselect_slot = body.get("reselect_slot", False)
                    if not isinstance(reselect_slot, bool):
                        raise ValueError("reselect_slot должен быть логическим значением.")
                    selected = None
                    if "fact_ids" in body:
                        ids = body["fact_ids"]
                        if not isinstance(ids, list) or not all(isinstance(fid, str) for fid in ids):
                            raise ValueError("fact_ids должен быть списком идентификаторов.")
                        selected = frozenset(ids)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                        if vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                            return
                        updated = runtime._build_pipeline(repo).redraft_awaiting(
                            vac,
                            runtime.profile,
                            letter_style=req_style,
                            reselect_slot=reselect_slot,
                            selected_fact_ids=selected,
                            expected_revision=body.get("revision"),
                        )
                    self._send_json(
                        200,
                        {
                            "vacancy_id": updated.vacancy_id,
                            "state": updated.state.value,
                            "resume_id": updated.resume_id,
                            "letter_style": updated.letter_style,
                            "judge_score": updated.judge_score,
                            "cover_letter": updated.cover_letter,
                        },
                    )
                    return

                if path.startswith("/api/applications/") and path.endswith("/outcome"):
                    vid = unquote(path[len("/api/applications/") : -len("/outcome")]).strip()
                    outcome_raw = str(body.get("outcome") or "").upper().strip()
                    if outcome_raw not in _ALLOWED_OUTCOMES:
                        self._send_json(400, {"error": f"Invalid outcome: {outcome_raw}"})
                        return
                    target_state = ApplicationState(outcome_raw)
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                        if rec is None:
                            self._send_json(404, {"error": f"Application not found: {vid}"})
                            return
                        from_state = rec.state
                        if target_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
                            self._send_json(400, {"error": f"Illegal transition: {from_state.value} -> {target_state.value}"})
                            return
                        event = ApplicationStateMachine.transition(
                            rec,
                            target_state,
                            f"WEB_OUTCOME:{target_state.value}",
                            now=utc_now(),
                        )
                        pull_already = rec.bandit_pull_counted
                        if rec.resume_id and target_state in {
                            ApplicationState.VIEWED,
                            ApplicationState.CHAT_AI_FOLLOWUP,
                            ApplicationState.INVITED,
                            ApplicationState.REJECTED,
                        }:
                            arm_id = ThompsonSamplingRouter.make_arm_id(
                                rec.resume_id, rec.letter_style or "direct_tech_bullets"
                            )
                            arms = {a.arm_id: a for a in repo.bandit_get_arms()}
                            if arm_id in arms:
                                router = ThompsonSamplingRouter()
                                updated_arm = router.update_arm_incremental(
                                    arms[arm_id],
                                    prev_outcome=from_state,
                                    outcome=target_state,
                                    pull_already_counted=pull_already,
                                )
                                repo.bandit_upsert_arm(updated_arm)
                                if updated_arm.pulls > arms[arm_id].pulls:
                                    rec.bandit_pull_counted = True
                        repo.commit_transition_atomic(rec, event)
                    self._send_json(200, {"vacancy_id": vid, "from": from_state.value, "state": target_state.value})
                    return

                if path == "/api/analyze/twin":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        vac = repo.get_vacancy(vid)
                    if vac is None:
                        self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                        return
                    twin = HH8ReaderDigitalTwin(runtime.policy).evaluate(vac, runtime.profile)
                    ats = ZeroFabricationResumeAdapter().adapt(vac, runtime.profile)
                    gap_diff = compute_keyword_gap_diff(vac, runtime.profile)
                    llm = build_llm_provider(runtime.policy, runtime.settings, provider_mode=runtime.llm_mode)
                    prep = InterviewPrepEngine(llm).build_prep_pack(vac, runtime.profile)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": vid,
                            "hh_twin": dataclasses.asdict(twin),
                            "ats_score": dataclasses.asdict(ats.ats_score),
                            "keyword_gap_diff": gap_diff,
                            "truth_grounded": ats.truth_grounded,
                            "evidence": ats.tailored_bullets,
                            "interview_topics": len(prep.topic_map),
                            "salary_brief": dataclasses.asdict(prep.salary_brief),
                        },
                    )
                    return

                if path == "/api/chat-draft":
                    vid = str(body.get("vacancy_id") or "vac_chat")
                    question = str(body.get("question") or "").strip()
                    if not question:
                        self._send_json(400, {"error": "question is required"})
                        return
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        llm = build_llm_provider(runtime.policy, runtime.settings, cache_repo=repo, provider_mode=runtime.llm_mode)
                        copilot = EmployerChatCoPilot(
                            llm,
                            clarification_repo=repo,
                            claim_verifier=ClaimVerifier(),
                            leak_guard=OutputLeakGuard(),
                        )
                        reply = copilot.draft_reply(ChatQuestion(vacancy_id=vid, text=question), runtime.profile)
                    self._send_json(200, dataclasses.asdict(reply))
                    return

                if path == "/api/profile/upload-file":
                    upload_res = runtime.upload_resume_file(
                        filename=str(body.get("filename") or "resume.txt"),
                        content_b64=str(body.get("content_b64") or ""),
                        candidate_id=str(body.get("candidate_id") or "cand_local_001"),
                        persist=bool(body.get("persist", True)),
                    )
                    self._send_json(200, upload_res)
                    return

                if path == "/api/ingest/career-feed":
                    feed_res = runtime.ingest_career_feed_upload(
                        filename=str(body.get("filename") or ""),
                        content_b64=str(body.get("content_b64") or ""),
                        max_age_days=body.get("max_age_days", 30),
                    )
                    self._send_json(200, feed_res, {"Cache-Control": "no-store"})
                    return

                if path == "/api/express":
                    vid = str(body.get("vacancy_id") or "").strip()
                    if vid:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            vac = repo.get_vacancy(vid)
                        if vac is None:
                            self._send_json(404, {"error": f"Vacancy not found: {vid}"})
                            return
                    else:
                        vac = _build_jd_vacancy(body)
                    with runtime.lock:
                        prof_snap = runtime.profile
                        pol_snap = runtime.policy
                    exp_res = analyze_vacancy_express(
                        vac,
                        prof_snap,
                        policy=pol_snap,
                        compact=bool(body.get("compact", False)),
                    )
                    self._send_json(200, exp_res)
                    return

                if path == "/api/autopilot/start":
                    raw_q = body.get("queries")
                    queries = [str(x).strip() for x in raw_q if str(x).strip()] if isinstance(raw_q, list) else None
                    immediate = body.get("run_immediately", True)
                    if not isinstance(immediate, bool):
                        raise ValueError("run_immediately принимает только true или false")
                    st = runtime.autopilot.start(
                        queries=queries,
                        area=str(body.get("area")) if body.get("area") is not None else None,
                        per_page=int(body["per_page"]) if body.get("per_page") is not None else None,
                        hydrate=int(body["hydrate"]) if body.get("hydrate") is not None else None,
                        interval_minutes=int(body.get("interval_minutes", 60)),
                        run_immediately=immediate,
                    )
                    self._send_json(200, st)
                    return

                if path == "/api/autopilot/run-once":
                    raw_q = body.get("queries")
                    queries = [str(x).strip() for x in raw_q if str(x).strip()] if isinstance(raw_q, list) else None
                    st = runtime.autopilot.run_once(
                        queries=queries,
                        area=str(body.get("area")) if body.get("area") is not None else None,
                        per_page=int(body["per_page"]) if body.get("per_page") is not None else None,
                        hydrate=int(body["hydrate"]) if body.get("hydrate") is not None else None,
                    )
                    self._send_json(200, st)
                    return

                if path == "/api/autopilot/stop":
                    self._send_json(200, runtime.autopilot.stop())
                    return

                if path == "/api/story-bank/adapt":
                    question = str(body.get("question") or "").strip()
                    if not question:
                        raise ValueError("question is required")
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        sb_records = repo.list_applications()
                        prof_snap = runtime.profile
                    bank = StoryBank()
                    bank.extract_from_applications(sb_records, prof_snap, require_verified=False)
                    raw_ids = body.get("fact_ids")
                    if isinstance(raw_ids, list) and raw_ids:
                        story = bank.add_story(
                            prof_snap,
                            [str(x) for x in raw_ids if str(x).strip()],
                            require_verified=bool(body.get("require_verified", False)),
                        )
                    else:
                        if not bank.stories and prof_snap.evidence_facts:
                            bank.add_story(prof_snap, (prof_snap.evidence_facts[0].fact_id,), require_verified=False)
                        picked = bank.select_stories_for_question(question, n=1)
                        if not picked:
                            raise ValueError("NO_ELIGIBLE_STORIES")
                        story = picked[0]
                    self._send_json(200, bank.adapt_story(story, question, prof_snap))
                    return

                if path == "/api/followup/schedule":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                    if rec is None:
                        raise KeyError(vid)
                    stage_override = str(body["stage_override"]) if body.get("stage_override") else None
                    actions = FollowupCadence().compute_followup_schedule(rec, stage_override=stage_override)
                    self._send_json(
                        200,
                        {
                            "vacancy_id": rec.vacancy_id,
                            "state": rec.state.value,
                            "actions": [a.to_dict() for a in actions],
                            "draft_only": True,
                            "auto_send": False,
                        },
                    )
                    return

                if path == "/api/followup/draft":
                    vid = str(body.get("vacancy_id") or "").strip()
                    with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                        rec = repo.get_application(vid)
                        prof_snap = runtime.profile
                    if rec is None:
                        raise KeyError(vid)
                    stage_override = str(body["stage_override"]) if body.get("stage_override") else None
                    cadence = FollowupCadence()
                    actions = cadence.compute_followup_schedule(rec, stage_override=stage_override)
                    if not actions:
                        raise ValueError("NO_FOLLOWUP_ACTION_AVAILABLE")
                    bank = StoryBank()
                    bank.extract_from_applications((rec,), prof_snap, require_verified=False)
                    self._send_json(200, cadence.generate_followup_draft(rec, actions[0], prof_snap, story_bank=bank))
                    return

                if path == "/api/reply/classify":
                    vid = str(body.get("vacancy_id") or "").strip()
                    text = str(body.get("text") or "")
                    days_silent = int(body["days_silent"]) if body.get("days_silent") is not None else None
                    clf = ReplyClassifier()
                    classification = clf.classify_reply(text, days_since_last_contact=days_silent)
                    rec = None
                    if vid:
                        with runtime.lock, SQLiteStateRepository(runtime.db_path) as repo:
                            rec = repo.get_application(vid)
                    if rec is None:
                        rec = ApplicationRecord(
                            vacancy_id=vid or "vac_reply",
                            employer_id="emp_ui",
                            state=ApplicationState.SUBMITTED,
                        )
                    suggestion = clf.suggest_tracker_update(rec, classification)
                    self._send_json(
                        200,
                        {
                            "classification": classification.to_dict(),
                            "suggestion": suggestion.to_dict(),
                            "auto_applied": False,
                        },
                    )
                    return

                if path == "/api/offer/read":
                    text = str(body.get("contract_text") or "").strip()
                    if not text:
                        raise ValueError("contract_text is required")
                    companion = ContractCompanion()
                    clauses = companion.read_contract(text)
                    contract_pack = companion.generate_lawyer_questions(clauses)
                    self._send_json(200, {"clauses": [c.to_dict() for c in clauses], **contract_pack})
                    return

                if path == "/api/offer/salary-gap":
                    gap = SalaryGapAnalyzer().analyze(
                        desired=body["desired_net_rub"],
                        advertised=body.get("advertised_amount"),
                        offered=body["offered_amount"],
                        currency=str(body.get("currency") or "RUR"),
                        gross=bool(body.get("gross", False)),
                        same_market=bool(body.get("same_market", True)),
                        competing_offer=body.get("competing_amount"),
                    )
                    clauses = []
                    if body.get("contract_text"):
                        clauses = ContractCompanion().read_contract(str(body["contract_text"]))
                    self._send_json(
                        200,
                        {"gap": gap.to_dict(), "negotiation_draft": generate_negotiation_draft(gap, clauses)},
                    )
                    return

                if path == "/api/agents/connect":
                    preview = body.get("dry_run", False)
                    if type(preview) is not bool:
                        raise ValueError("dry_run должен быть логическим значением")
                    if not preview and body.keys() - {"dry_run", "verify_live"}:
                        raise ValueError("Адрес и файлы конфигурации можно задать только через CLI")
                    self._send_json(200, self._agent_settings(preview=preview))
                    return

                self._send_json(404, {"error": "Not found"})
            except KeyError:
                self._send_json(404, {"error": "Resource not found"})
            except HumanInterventionRequired:
                self._send_json(403, {"error": "Площадка запросила действие человека. Откройте hh.ru и проверьте доступ. "
                                               "Для разбора текста доступен ручной ввод."})
            except (MandateError, SecurityViolationError) as exc:
                self._send_json(403, {"error": str(exc)})
            except (AlreadyRunningError, DraftChangedError, IllegalStateTransitionError) as exc:
                self._send_json(409, {"error": str(exc)})
            except (ValueError, HHAgentError) as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception:
                traceback.print_exc(file=sys.stderr)
                self._send_json(500, {"error": "Internal server error"})

    return _WebHandler


def create_web_dashboard_server(
    *,
    policy: ApplicationPolicy,
    profile: CandidateProfile,
    db_path: str | Path,
    review_dir: str | Path = "outputs/review_queue",
    policy_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    tool_profile: str = "full",
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    llm_mode: str = "auto",
    hh_client: OfficialHHApiClient | None = None,
) -> tuple[ThreadingHTTPServer, _DashboardRuntime]:
    """Создаёт `ThreadingHTTPServer` локального Web Control Center (fail-closed для не-loopback)."""
    if not is_loopback_host(host) and not auth_token:
        raise ValueError("Non-loopback Web Control Center binding requires Bearer auth token (--auth-token-env)")
    effective_hosts = list(allowed_hosts)
    clean_host = host.strip().lower().strip("[]")
    if clean_host not in {"0.0.0.0", "::", ""} and not is_loopback_host(clean_host):
        effective_hosts.append(clean_host)
    runtime = _DashboardRuntime(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        profile_path=profile_path,
        enable_mcp=enable_mcp,
        tool_profile=tool_profile,
        llm_mode=llm_mode,
        hh_client=hh_client,
    )
    handler = _make_handler(
        runtime,
        auth_token=auth_token,
        allowed_origins=tuple(allowed_origins),
        allowed_hosts=tuple(effective_hosts),
        mcp_sessions={},
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server, runtime


def serve_web_dashboard(
    *,
    policy: ApplicationPolicy,
    profile: CandidateProfile,
    db_path: str | Path,
    review_dir: str | Path = "outputs/review_queue",
    policy_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8787,
    enable_mcp: bool = False,
    tool_profile: str = "full",
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
    llm_mode: str = "auto",
    open_browser: bool = False,
    inbox_dir: Path | None = None,
    daily_backup_dir: Path | None = None,
) -> None:
    server, runtime = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=review_dir,
        policy_path=policy_path,
        profile_path=profile_path,
        host=host,
        port=port,
        enable_mcp=enable_mcp,
        tool_profile=tool_profile,
        auth_token=auth_token,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
        llm_mode=llm_mode,
    )
    raw_host = server.server_address[0]
    bound_host = raw_host.decode("ascii", errors="replace") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host)
    bound_port = server.server_address[1]
    url = f"http://{bound_host}:{bound_port}/"
    sys.stderr.write(f"[hh-agent-web] Control Center listening on {url}" + (" (MCP at /mcp)\n" if enable_mcp else "\n"))
    if open_browser:
        webbrowser.open(url)
    try:
        if inbox_dir is not None:
            runtime.start_inbox(inbox_dir)
        if daily_backup_dir is not None:
            runtime.start_daily_backups(daily_backup_dir)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if runtime.inbox is not None:
            runtime.inbox.stop()
        if runtime.backups is not None:
            runtime.backups.stop()
        runtime.autopilot.stop()
        server.server_close()


def main_cli(argv: list[str] | None = None) -> int:
    """Та же конфигурация и защита профиля, что у команды serve."""
    from .cli import main

    return main(["serve", *(sys.argv[1:] if argv is None else argv)])
