"""Общие константы и фасадный lookup для подкоманд CLI."""

from __future__ import annotations

import sys
from typing import Any

DEFAULT_POLICY_PATH = "config/config.example.toml"
DEFAULT_DB_PATH = "outputs/hh_agent.db"
DEFAULT_DEMO_DB_PATH = "outputs/demo.db"
DEFAULT_PROFILE_PATH = "data/fixtures/candidate_profile.example.json"
LOCAL_PROFILE_PATH = "data/private/candidate_profile.json"
LOCAL_POLICY_PATH = "config/config.local.toml"
FIXTURE_TIME = "2026-12-26T18:00:00+03:00"


def _cli_attr(name: str, default: Any) -> Any:
    facade = sys.modules.get("hh_agent.interfaces.cli")
    return getattr(facade, name, default) if facade is not None else default
