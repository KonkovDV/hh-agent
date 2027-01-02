"""Проверка защитных HTTP-заголовков Web и MCP (2027)."""

from __future__ import annotations

import http.client
import threading
from pathlib import Path

from hh_agent.domain.models import ApplicationPolicy
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.interfaces.mcp_http import create_mcp_http_server
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]


def _get_headers(port: int, path: str) -> dict[str, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 200
        return {k.lower(): v for k, v in resp.getheaders()}
    finally:
        conn.close()


def test_web_and_mcp_http_security_headers(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "web.db",
        review_dir=tmp_path / "review",
        host="127.0.0.1",
        port=0,
    )
    mcp_srv = create_mcp_http_server(
        MCPToolRegistry(policy=ApplicationPolicy(), profile=profile),
        host="127.0.0.1",
        port=0,
    )
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (web_srv, mcp_srv)]
    for thread in threads:
        thread.start()
    try:
        web_headers = _get_headers(web_srv.server_address[1], "/health")
        assert web_headers["x-frame-options"] == "DENY"
        assert web_headers["referrer-policy"] == "no-referrer"
        assert web_headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
        mcp_headers = _get_headers(mcp_srv.server_address[1], "/health")
        assert mcp_headers["cache-control"] == "no-store"
        assert mcp_headers["x-frame-options"] == "DENY"
        assert mcp_headers["referrer-policy"] == "no-referrer"
    finally:
        for server in (web_srv, mcp_srv):
            server.shutdown()
            server.server_close()
