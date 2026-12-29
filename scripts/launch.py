"""Run the checkout locally, without installing packages or activating a virtualenv."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 12):  # noqa: UP036 - this script runs before package installation
        sys.exit("hh-agent requires Python 3.12 or later.")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "src"))

    from hh_agent.interfaces import cli

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument("--connect-agents", action="store_true", help="Auto-configure Antigravity and Codex MCP before start")
    parser.add_argument("--check", action="store_true", help="Run doctor and exit")
    args, extra = parser.parse_known_args(argv)
    if extra and not args.check:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    if args.demo:
        policy = cli.DEFAULT_POLICY_PATH
        profile = "outputs/demo/candidate_profile.json"
        db = "outputs/demo/hh_agent.db"
        review = "outputs/demo/review_queue"
    else:
        if not args.check and cli.main(["init"]):
            return 1
        policy = cli.LOCAL_POLICY_PATH
        profile = cli.LOCAL_PROFILE_PATH
        db = cli.DEFAULT_DB_PATH
        review = "outputs/review_queue"

    source = profile if Path(profile).exists() or not (args.demo or args.check) else cli.DEFAULT_PROFILE_PATH
    if args.check and not Path(policy).exists():
        policy = cli.DEFAULT_POLICY_PATH
    paths = ["--policy", policy, "--profile", source, "--db", db]
    result = cli.main(["doctor", *paths, *extra])
    if result or args.check:
        return result

    serve = [
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(args.port),
        "--with-mcp",
        "--policy",
        policy,
        "--profile",
        profile,
        "--db",
        db,
        "--review-dir",
        review,
    ]
    if args.demo:
        if not Path(db).exists() and cli.main(["demo", *paths, "--review-dir", review]):
            return 1
        serve.extend(["--fallback-profile", cli.DEFAULT_PROFILE_PATH, "--llm-mode", "heuristic", "--no-inbox"])
    if args.open_browser:
        serve.append("--open-browser")
    if args.connect_agents and not args.demo:
        cli.main(["connect-agents", "--url", f"http://127.0.0.1:{args.port}/mcp", "--env-file", ".env", "--no-probe"])
    return cli.main(serve)


if __name__ == "__main__":
    raise SystemExit(main())
