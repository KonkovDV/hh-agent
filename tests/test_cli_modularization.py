"""Проверка модульного фасада CLI и пакета `interfaces/cli_cmd/`."""

from __future__ import annotations

from pathlib import Path

from hh_agent.interfaces import cli
from hh_agent.interfaces.cli_cmd import cmd_eval, cmd_ops, common, parser


def test_cli_facade_reexports_modular_cli_cmd_package() -> None:
    assert cli.build_parser is parser.build_parser
    assert cli._build_pipeline is cmd_ops._build_pipeline
    assert cli._load_blind_bundle is cmd_eval._load_blind_bundle
    assert cli.DEFAULT_POLICY_PATH == common.DEFAULT_POLICY_PATH
    assert cli.DEFAULT_DB_PATH == common.DEFAULT_DB_PATH
    assert cli.DEFAULT_PROFILE_PATH == common.DEFAULT_PROFILE_PATH
    assert cli.FIXTURE_TIME == common.FIXTURE_TIME
    cli_path = Path(__file__).resolve().parents[1] / "src/hh_agent/interfaces/cli.py"
    assert len(cli_path.read_text(encoding="utf-8").splitlines()) < 850
