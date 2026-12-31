"""Регрессионные тесты линейного разбора (анти-ReDoS) и определения work_format."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

import pytest

from hh_agent.application.offer_stage import ContractCompanion
from hh_agent.application.radar_tools import (
    TelegramVacancyParser,
    _strip_html_clean,
    parse_hh_jobposting_html,
)
from hh_agent.infrastructure.hh_api_adapter import strip_hh_html
from hh_agent.interfaces.web_dashboard import (
    _match_application_bundle_route,
    _match_ats_verify_route,
    _match_resume_export_route,
)

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def test_linear_html_and_contract_parsers_resist_adversarial_inputs() -> None:
    t0 = time.perf_counter()
    _strip_html_clean("<" * 30_000)
    assert time.perf_counter() - t0 < 0.35

    t0 = time.perf_counter()
    strip_hh_html("<" * 30_000)
    assert time.perf_counter() - t0 < 0.35

    t0 = time.perf_counter()
    res_title = parse_hh_jobposting_html("<title" * 15_000, now=NOW)
    assert res_title["status"] == "CLOSED_NO_JSONLD"
    assert time.perf_counter() - t0 < 0.35

    t0 = time.perf_counter()
    res_ld = parse_hh_jobposting_html('<script type="application/ld+json">' * 5_000, now=NOW)
    assert res_ld["status"] == "CLOSED_NO_JSONLD"
    assert time.perf_counter() - t0 < 0.35

    t0 = time.perf_counter()
    ContractCompanion().read_contract("Оклад 200 000. " + " " * 30_000 + "a")
    assert time.perf_counter() - t0 < 0.35

    t0 = time.perf_counter()
    long_path = "/api/applications/a" * 3_000
    assert _match_application_bundle_route(long_path) is None
    assert _match_ats_verify_route(long_path) is None
    assert _match_resume_export_route(long_path) is None
    assert time.perf_counter() - t0 < 0.35


def test_web_route_matchers_exact_behavior() -> None:
    assert _match_application_bundle_route("/api/applications/vac-123/bundle") == "vac-123"
    assert _match_application_bundle_route("/api/applications//bundle") is None
    assert _match_application_bundle_route("/api/applications/a/b/bundle") == "a/b"
    assert _match_ats_verify_route("/api/ats-verify/vac-456") == "vac-456"
    assert _match_ats_verify_route("/api/ats-verify/") is None
    assert _match_resume_export_route("/api/resume-docx/vac-1") == ("docx", "vac-1")
    assert _match_resume_export_route("/api/resume-html/vac-2") == ("html", "vac-2")
    assert _match_resume_export_route("/api/resume-pdf/vac-2") is None
    assert _match_resume_export_route("/api/resume-tex/") is None


def test_jobposting_ld_json_charset_title_entities_and_math() -> None:
    job = {
        "@type": "JobPosting",
        "title": "Python &amp; Go Engineer",
        "description": "Опыт: a < b &amp; c > d, удалённо.",
        "validThrough": "2099-01-01",
    }
    html_doc = (
        '<html><head><title>Python &amp; Go</title></head><body>'
        f'<script type="application/ld+json; charset=utf-8">{json.dumps(job, ensure_ascii=False)}</script>'
        "</body></html>"
    )
    parsed = parse_hh_jobposting_html(html_doc, now=NOW)
    assert parsed["is_open"] is True
    vac = parsed["vacancy"]
    assert vac.title == "Python & Go Engineer"
    assert vac.work_format == "remote"

    closed_html = "<html><head><title>Python &amp; Go — архив</title></head><body>empty</body></html>"
    closed = parse_hh_jobposting_html(closed_html, now=NOW)
    assert closed["status"] == "CLOSED_NO_JSONLD"
    assert closed["vacancy"].title == "Python & Go — архив"

    assert _strip_html_clean("a < b &amp; c > d <b>bold</b>") == "a < b & c > d bold"
    assert strip_hh_html("Hello &lt;b&gt;world&lt;/b&gt;<br/>next") == "Hello <b>world</b>\nnext"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Python Engineer, удалённо", "remote"),
        ("Python Engineer, удаленно", "remote"),
        ("Удалённая работа, Python", "remote"),
        ("Можно на удалёнке из РФ", "remote"),
        ("Backend Developer, remote", "remote"),
        ("Гибридный формат в Москве", "hybrid"),
        ("Вакансия удалена автором", "office"),
        ("Резюме удалено из поиска", "office"),
    ],
)
def test_work_format_yo_normalization_and_deleted_guard(text: str, expected: str) -> None:
    tg = TelegramVacancyParser().parse_raw_post(f"{text}\nPython, PostgreSQL").vacancy
    assert tg.work_format == expected

    job = {
        "@type": "JobPosting",
        "title": "Python Engineer",
        "description": text,
        "validThrough": "2099-01-01",
    }
    html_doc = f'<script type="application/ld+json">{json.dumps(job, ensure_ascii=False)}</script>'
    parsed = parse_hh_jobposting_html(html_doc, now=NOW)
    assert parsed["vacancy"].work_format == expected
