"""Диагностика готовности к изменению правил доступа API hh.ru (2027-02-08).

По умолчанию работает полностью оффлайн (`0` сетевых вызовов):
- сверяет статус `hh_api_access_advisory()` относительно даты `2027-02-08`;
- проверяет работоспособность альтернативных оффлайн-каналов (`import_career_feed` + `analyze_vacancy_express`);
- печатает Zero-PII JSON-отчёт без секретов и локальных путей.

С явным флагом `--live` дополнительно выполняет диагностический запрос `OfficialHHApiClient.health_check()`
(с чтением `HH_ACCESS_TOKEN` из `.env`/окружения без вывода токена).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from hh_agent.application.express import analyze_vacancy_express  # noqa: E402
from hh_agent.infrastructure.career_page_import import import_career_feed  # noqa: E402
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient, hh_api_access_advisory  # noqa: E402
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies  # noqa: E402
from hh_agent.infrastructure.runtime_config import load_dotenv_file, load_runtime_settings  # noqa: E402


def run_api_pivot_check(*, live: bool = False, as_of: date | None = None) -> dict[str, Any]:
    """Проверяет готовность оффлайн-каналов и (опционально) живую доступность `api.hh.ru`."""
    ref_date = as_of or datetime.now(UTC).date()
    load_dotenv_file(ROOT / ".env")
    settings = load_runtime_settings(ROOT / "config" / "config.example.toml")
    advisory = hh_api_access_advisory(as_of=ref_date, has_oauth_token=bool(settings.hh_access_token))

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    sample_vac = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")[0]
    ref_now = datetime(ref_date.year, ref_date.month, ref_date.day, 12, 0, tzinfo=UTC)
    express_res = analyze_vacancy_express(sample_vac, profile, now=ref_now)
    with tempfile.TemporaryDirectory(prefix="hh-pivot-") as tmp:
        tmp_path = Path(tmp)
        feed_file = tmp_path / "sample_feed.json"
        feed_file.write_text(
            json.dumps(
                [
                    {
                        "id": "pivot_smoke_1",
                        "title": "Python Backend Developer",
                        "company": "Учебная Компания",
                        "location": "Москва",
                        "work_format": "remote",
                        "salary_from": 240000,
                        "salary_to": 300000,
                        "currency": "RUR",
                        "gross": False,
                        "status": "open",
                        "published_at": ref_now.isoformat(),
                        "skills": ["Python", "FastAPI", "PostgreSQL"],
                        "description": "Разработка API на Python, FastAPI и PostgreSQL.",
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        inbox_dir = tmp_path / "inbox"
        feed_report = import_career_feed(feed_file, out_inbox_dir=inbox_dir, now=ref_now)
        md_created = len(list(inbox_dir.glob("*.md"))) == 1

    offline_ready = bool(
        feed_report.created_ids
        and md_created
        and express_res.get("verdict") is not None
    )

    live_probe: dict[str, Any] | None = None
    if live:
        client = OfficialHHApiClient(
            access_token=settings.hh_access_token,
            hh_user_agent=settings.hh_user_agent,
        )
        raw_health = client.health_check()
        live_probe = {
            "ok": bool(raw_health.get("ok")),
            "status": str(raw_health.get("status", "unknown")),
            "migration_required": not bool(raw_health.get("ok")),
        }

    return {
        "ok": offline_ready,
        "live_probe_executed": bool(live),
        "offline_channels_ready": offline_ready,
        "career_feed_smoke_created": len(feed_report.created_ids),
        "express_smoke_verdict": express_res.get("verdict"),
        "advisory": advisory,
        "live_probe": live_probe,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Выполнить опциональную живую пробу api.hh.ru")
    parser.add_argument("--as-of", help="Опорная дата YYYY-MM-DD для проверки относительно 2027-02-08")
    args = parser.parse_args(argv)
    ref = date.fromisoformat(args.as_of) if args.as_of else None
    report = run_api_pivot_check(live=args.live, as_of=ref)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
