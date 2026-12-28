"""Проверка публичных примеров из архива исходников. Достаточно Python 3.12+."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "data" / "fixtures"


def run_cli(directory: Path, *args: str) -> Any:
    # Пустой рабочий каталог исключает локальные .env и БД. Не загружаем site-packages.
    output = subprocess.check_output(
        [sys.executable, "-B", "-S", "-m", "hh_agent", *args],
        cwd=directory, env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"},
    )
    return json.loads(output)


def check_examples() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        profile = FIXTURES / "candidate_profile.example.json"
        vacancies = FIXTURES / "sample_vacancies_osint.json"
        args = ["compare-offers", "--profile", str(profile), "--vacancies"]
        offers = run_cli(work, *args, str(vacancies))
        if offers != run_cli(work, *args, str(vacancies)) or not offers["ranked"]:
            raise ValueError("Пустой или невоспроизводимый результат compare-offers")
        moved = run_cli(work, *args, str(vacancies), "--relocation-ready")
        control = work / "control.json"
        sample = json.loads(vacancies.read_text(encoding="utf-8"))[0]
        control.write_text(json.dumps([{**sample, "area": "Другой город", "work_format": "office"}]), encoding="utf-8")
        scores = [
            run_cli(work, *args, str(control), *flags)["ranked"][0]["dimensions"]["format_location"]
            for flags in ([], ["--relocation-ready"])
        ]
        if scores[1] <= scores[0]:
            raise ValueError("Не учтена готовность к переезду")
        tools = run_cli(work, "mcp-tools")
        if len(tools) != 24 or len({tool["name"] for tool in tools}) != len(tools) or not all(
            tool["annotations"]["readOnlyHint"] is True for tool in tools
        ):
            raise ValueError("Нарушен контракт каталога MCP")
        return {
            "data_origin": "synthetic_fixtures",
            "offers": len(offers["ranked"]),
            "ranking": [
                {key: row[key] for key in ("rank", "vacancy_id", "overall_5", "grade")}
                for row in offers["ranked"]
            ],
            "relocation_changes_sample": offers != moved,
            "other_city_office": {"default": scores[0], "relocation_ready": scores[1]},
            "read_only_tools": len(tools),
        }


if __name__ == "__main__":
    print(json.dumps(check_examples(), indent=2))
