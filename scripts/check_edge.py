"""Exercise the VPS compose stack on an internal network, with no published ports."""

from __future__ import annotations

import http.client
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DOMAIN = "edge.local"


def launcher_test(launcher: str) -> str:
    """Run the real Bash launcher inside the test container, stopping at the Docker boundary."""
    return r"""
set -euo pipefail
cd "$(mktemp -d)"
mkdir deploy
cat >deploy/deploy-vps.sh <<'END_LAUNCHER'
""" + launcher + r"""
END_LAUNCHER
docker() {
    [[ "$DOMAIN" == "edge.local" && "$*" == "compose "*" --wait "* ]]
    touch started
}
export -f docker
unset DOMAIN HH_AGENT_MCP_TOKEN
if bash deploy/deploy-vps.sh https://edge.local 2>/dev/null; then exit 1; fi
if DOMAIN=other.local bash deploy/deploy-vps.sh edge.local 2>/dev/null; then exit 1; fi
[[ ! -e .env && ! -e started ]]
printf 'HH_AGENT_MCP_TOKEN=\n' >.env.example
first=$(bash deploy/deploy-vps.sh edge.local)
[[ -f started && "$(stat -c %a .env)" == 600 ]]
token=$(sed -n 's/^HH_AGENT_MCP_TOKEN=//p' .env)
[[ ${#token} -ge 32 && "$first" != *"$token"* ]]
cp .env before
second=$(DOMAIN=edge.local bash deploy/deploy-vps.sh)
[[ "$second" != *"$token"* ]]
cmp -s before .env
echo "Launcher: domain validation, file permissions and token reuse OK"
"""


def probe(second_client: bool) -> None:
    context = ssl.create_default_context(cadata=os.environ["EDGE_TEST_CA"])
    token = os.environ["HH_AGENT_MCP_TOKEN"]
    client = http.client.HTTPSConnection(DOMAIN, context=context, timeout=5)
    initialize = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "probe", "version": "1"}, "capabilities": {}},
    })

    def expect(path: str, status: int, *, auth: bool = True) -> None:
        headers = {"Content-Type": "application/json", "Origin": f"https://{DOMAIN}"}
        if auth:
            headers["Authorization"] = f"Bearer {token}"
        body = initialize if path == "/mcp" else None
        client.request("POST" if body else "GET", path, body, headers)
        response = client.getresponse()
        data = response.read()
        if response.status != status:
            raise RuntimeError(f"{path}: HTTP {response.status}, expected {status}")
        if status == 429 and not 1 <= int(response.getheader("Retry-After") or 0) <= 60:
            raise RuntimeError(f"{path}: invalid Retry-After")
        if status == 200 and body and "serverInfo" not in json.loads(data)["result"]:
            raise RuntimeError("Missing MCP server info")

    try:
        expect("/health", 200, auth=False)
        expect("/mcp", 200)
        if second_client:
            expect("/api/inbox/status", 200)
            print("Independent client: MCP and API available")
            return
        for _ in range(59):
            expect("/mcp", 401, auth=False)
        expect("/mcp", 429)
        # Exercise the same stdio transport as Codex against a real proxy rejection.
        with tempfile.NamedTemporaryFile() as cert:
            cert.write(os.environ["EDGE_TEST_CA"].encode("ascii"))
            cert.flush()
            bridge = subprocess.run(
                ["hh-agent", "mcp-bridge", "--url", f"https://{DOMAIN}/mcp"],
                env={**os.environ, "SSL_CERT_FILE": cert.name},
                input=initialize + "\n", capture_output=True, text=True, timeout=10, check=True,
            )
        reply = json.loads(bridge.stdout)
        if reply.get("id") != 1 or reply["error"]["data"]["http_status"] != 429:
            raise RuntimeError("The stdio bridge did not report the MCP limit")
        if not 1 <= reply["error"]["data"]["retry_after_seconds"] <= 60:
            raise RuntimeError("The stdio bridge lost Retry-After")
        print("Codex stdio: JSON-RPC request ID and Retry-After preserved")
        expect("/api/inbox/status", 401, auth=False)
        for _ in range(119):
            expect("/api/inbox/status", 200)
        expect("/api/inbox/status", 429)
        expect("/health", 200, auth=False)
        print("TLS verified, MCP #61 and API #121: HTTP 429 with Retry-After, /health: HTTP 200")
    finally:
        client.close()


def check_stack(work: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    (work / "deploy").mkdir()
    shutil.copyfile(root / "deploy/docker-compose.https.yml", work / "deploy/docker-compose.https.yml")
    (work / ".env").write_text(f"HH_AGENT_MCP_TOKEN={secrets.token_urlsafe(32)}\n", encoding="utf-8")
    # Use the real build contexts and a fresh Compose project. Never mount the operator's .env or database.
    overlay = f"""services:
  caddy:
    build:
      context: {json.dumps((root / "deploy").as_posix())}
    ports: !reset []
    volumes:
      - type: bind
        source: {json.dumps((root / "deploy/Caddyfile").as_posix())}
        target: /etc/caddy/Caddyfile
        read_only: true
    networks:
      default:
        aliases: [{DOMAIN}]
  hh-agent-web:
    build:
      context: {json.dumps(root.as_posix())}
networks:
  default:
    internal: true
"""
    (work / "test.yml").write_text(overlay, encoding="utf-8")
    command = ["docker", "compose", "-p", "hh-edge-" + secrets.token_hex(6), "--env-file", ".env",
               "-f", "deploy/docker-compose.https.yml", "-f", "test.yml"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "HH_AGENT_"))}
    env["DOMAIN"] = DOMAIN
    env["HH_AGENT_CONFIG_FILE"] = (root / "config/config.example.toml").as_posix()

    def compose(*args: str, stdin: str | None = None, capture: bool = False, timeout: int = 120) -> str:
        result = subprocess.run(
            [*command, *args], cwd=work, env=env, input=stdin.encode("utf-8") if stdin is not None else None,
            stdout=subprocess.PIPE if capture else None, timeout=timeout, check=True,
        )
        return result.stdout.decode("utf-8") if result.stdout else ""

    config = json.loads(compose("config", "--format", "json", capture=True))
    if any(s.get("ports") for s in config["services"].values()) or not config["networks"]["default"]["internal"]:
        raise RuntimeError("Expected an internal Docker network without published ports")
    try:
        compose("up", "-d", "--build", "--wait", "--wait-timeout", "120", timeout=1200)
        launcher = (root / "deploy/deploy-vps.sh").read_text(encoding="utf-8")
        compose("exec", "-T", "hh-agent-web", "bash", "-s", stdin=launcher_test(launcher))
        for _ in range(30):
            ca = compose("exec", "-T", "caddy", "sh", "-c",
                         "cat /data/caddy/pki/authorities/local/root.crt 2>/dev/null || true", capture=True)
            if ca:
                break
            time.sleep(0.5)
        if not ca:
            raise RuntimeError("Caddy local CA was not created")
        env["EDGE_TEST_CA"] = ca
        script = Path(__file__).read_text(encoding="utf-8")
        compose("exec", "-T", "-e", "EDGE_TEST_CA", "hh-agent-web", "python", "-", "first", stdin=script)
        compose("run", "--rm", "--no-deps", "-T", "-e", "EDGE_TEST_CA", "--entrypoint", "python",
                "hh-agent-web", "-", "second", stdin=script)
    finally:
        compose("down", "--volumes", "--rmi", "local", "--timeout", "5")


if __name__ == "__main__":
    if sys.argv[1:] in (["first"], ["second"]):
        probe(sys.argv[1] == "second")
    else:
        with tempfile.TemporaryDirectory(prefix="hh-edge-") as tmp:
            check_stack(Path(tmp))
