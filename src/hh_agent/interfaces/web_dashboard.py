"""Локальная панель управления, API для работы с откликами и сервер MCP."""

from __future__ import annotations

import sys
import webbrowser
from collections.abc import Sequence
from http.server import ThreadingHTTPServer
from pathlib import Path

from hh_agent.application.skill_graph import analyze_career_gap as analyze_career_gap
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
)
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.runtime_config import build_llm_provider as build_llm_provider
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository as SQLiteStateRepository

from .mcp_http import (
    SessionStore,
    is_loopback_host,
)
from .web.handler import _make_handler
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
        mcp_sessions=SessionStore(),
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
