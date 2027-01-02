"""Нормализация вставленных вакансий и разбор маршрутов панели."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from typing import Any, Final
from urllib.parse import urlsplit

from hh_agent.application.nlp_guard import extract_positive_tech_terms
from hh_agent.application.radar_tools import TelegramVacancyParser
from hh_agent.application.scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS
from hh_agent.domain.models import SalaryRange, Vacancy, utc_now
from hh_agent.safety import safe_slug

_HH_VAC_URL_RE: Final = re.compile(r"https?://(?:[a-z]{1,24}\.)?hh\.ru/vacancy/(\d+)", re.IGNORECASE)
_RESUME_EXTS: Final = frozenset({"tex", "json", "html", "docx"})


def _match_application_bundle_route(path: str) -> str | None:
    prefix = "/api/applications/"
    suffix = "/bundle"
    if path.startswith(prefix) and path.endswith(suffix) and len(path) > len(prefix) + len(suffix):
        return path[len(prefix) : -len(suffix)]
    return None


def _match_ats_verify_route(path: str) -> str | None:
    prefix = "/api/ats-verify/"
    if path.startswith(prefix) and len(path) > len(prefix):
        return path[len(prefix) :]
    return None


def _match_resume_export_route(path: str) -> tuple[str, str] | None:
    prefix = "/api/resume-"
    if not path.startswith(prefix):
        return None
    ext, sep, vid = path[len(prefix) :].partition("/")
    if sep and ext in _RESUME_EXTS and vid:
        return ext, vid
    return None


def _clarification(raw: str | None, reason: str | None) -> list[dict[str, str]]:
    if reason != "QUALIFICATION_UNKNOWN" or not raw:
        return []
    try:
        report = json.loads(raw)
        questions = {g["criterion_id"]: g["likely_question"] for g in report["proactive_chat_gaps"]}
        return [
            {"quote": ev.get("vacancy_quote") or ev["criterion_text"], "question": questions[ev["criterion_id"]]}
            for ev in report["evaluations"] if ev["is_mandatory"] and ev["verdict"] == "unknown"
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def _build_jd_vacancy(body: dict[str, Any]) -> Vacancy:
    title = str(body.get("title") or "").strip()
    employer_name = str(body.get("employer_name") or "").strip()
    area = str(body.get("area") or "").strip()
    work_format = str(body.get("work_format") or "").strip().lower()
    desc = str(body.get("description") or body.get("raw_text") or "").strip()
    url_raw = str(body.get("url") or body.get("hh_url") or "").strip()
    salary_text = str(body.get("salary_text") or "").strip()
    if not desc:
        raise ValueError("title and description are required")

    combined_for_parse = "\n".join(p for p in (title, salary_text, desc) if p)
    result = TelegramVacancyParser().parse_raw_post(combined_for_parse, channel="browser_hh")
    parsed = result.vacancy
    if not isinstance(body.get("has_test", False), bool):
        raise ValueError("Уточните, есть ли у вакансии тестовое задание.")
    if url_raw and (urlsplit(url_raw).scheme not in {"https", "http"} or not urlsplit(url_raw).hostname):
        raise ValueError("Укажите полную ссылку на вакансию или оставьте поле пустым.")
    has_test = parsed.has_test or bool(body.get("has_test"))
    if result.source == "hh_html_jsonld":
        external = url_raw and not _HH_VAC_URL_RE.fullmatch(url_raw.split("?")[0].split("#")[0].rstrip("/"))
        return dataclasses.replace(parsed, has_test=has_test, response_url=url_raw if external else None)
    if not title:
        title = parsed.title
    if not employer_name:
        employer_name = parsed.employer_name if parsed.employer_name != "browser_hh" else "Не указан"
    if not area:
        area = parsed.area or "Москва"
    if work_format not in {"remote", "hybrid", "office", "field"}:
        work_format = parsed.work_format

    hh_match = (_HH_VAC_URL_RE.fullmatch(url_raw.split("?")[0].split("#")[0].rstrip("/"))
                if url_raw else _HH_VAC_URL_RE.search(desc))
    if hh_match:
        vid = safe_slug(hh_match.group(1), "vacancy_id")
        resp_url: str | None = None
    else:
        digest = hashlib.sha256(f"{title}|{employer_name}|{desc}".encode()).hexdigest()
        vid = safe_slug(f"jd_{digest[:12]}", "vacancy_id")
        resp_url = url_raw or None

    emp_digest = hashlib.sha256(employer_name.casefold().encode()).hexdigest()[:10]
    emp_id = safe_slug(f"emp_jd_{emp_digest}", "employer_id")

    raw_skills = body.get("key_skills")
    if isinstance(raw_skills, list) and any(str(s).strip() for s in raw_skills):
        skills = tuple(str(s).strip() for s in raw_skills if str(s).strip())
    else:
        skills = tuple(sorted(extract_positive_tech_terms(f"{title}\n{desc}", PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)))

    sal_from_raw = body.get("salary_from")
    sal_to_raw = body.get("salary_to")
    if sal_from_raw is not None or sal_to_raw is not None:
        salary: SalaryRange | None = SalaryRange(
            from_amount=int(sal_from_raw) if sal_from_raw not in (None, "") else None,
            to_amount=int(sal_to_raw) if sal_to_raw not in (None, "") else None,
            currency=str(body.get("salary_currency") or "RUR").upper(),
            gross=bool(body.get("salary_gross", False)),
        )
    else:
        salary = parsed.salary

    return Vacancy(
        vacancy_id=vid,
        employer_id=emp_id,
        employer_name=employer_name,
        title=title,
        area=area,
        work_format=work_format,
        professional_role=title,
        key_skills=skills,
        description=desc,
        published_at=utc_now(),
        salary=salary,
        response_url=resp_url,
        has_test=has_test,
    )
