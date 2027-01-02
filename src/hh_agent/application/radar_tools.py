"""Инструменты из экосистемы Product Radar («Сопровод», «HHBro», «JobRemind»).

1. `TelegramVacancyParser` — разбор сырых постов TG-каналов в доменную модель `Vacancy`
   с извлечением прямых контактов HR.
2. `VacancyRedFlagDetector` — 9-факторный детектор рисков/токсичности вакансии
   и проверочные вопросы работодателю.
3. `KanbanTrackerEngine` — группировка воронки в 5 колонок, просроченные follow-up
   напоминания и автономный XSS-безопасный оффлайн HTML.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Any, Final

from hh_agent.domain.models import (
    ApplicationRecord,
    ApplicationState,
    SalaryRange,
    Vacancy,
    parse_iso_dt,
    utc_now,
)
from hh_agent.domain.salary_tax import as_gross, mrot_info_for_date

from .employer_osint import detect_ai_inflated_vacancy, detect_tk_rf_risk_signals
from .nlp_guard import extract_positive_tech_terms
from .skill_graph import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS

_PARSER_TECH_TERMS: Final[frozenset[str]] = PARSER_TECH_TERMS
_PARSER_SYNONYM_MAP: Final[dict[str, str]] = PARSER_SYNONYM_MAP

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_TG_HANDLE_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z][A-Za-z0-9_]{4,31}\b")
_COMPANY_LINE_RE = re.compile(r"(?:компан\w*|работодатель)\s*[:\-—]\s*([^\n.;,]{2,60})", re.IGNORECASE)
_IN_COMPANY_RE = re.compile(r"\bв\s+([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё0-9\- ]{1,35}?)(?=[.,;\n]|$)")

# В monthly_pay горизонтальные пробелы сводятся к одному до разбора условий.
_FULL_RUB = r"(?:\d[ _]?\d{3}[ _]?\d{3}|\d{2,3}[ _]?\d{3})"
_THOUSANDS = r"(?:[кk]|тыс\.?)(?!\w)"
_RUB_UNIT = r"(?:₽|руб(?:\.|л[а-яё]*)?|р\.|rub|rur|net|gross|гросс|на руки|до вычета)(?!\w)"
_RUB_BOUND = rf"({_FULL_RUB}|\d{{2,3}})(?: ?({_THOUSANDS}))?(?!\d)"
_SALARY_RANGE_RUB_RE = re.compile(
    rf"(?<!\w){_RUB_BOUND}(?: ?{_RUB_UNIT})? ?(?:[-–—]|до) ?{_RUB_BOUND}", re.IGNORECASE,
)
_SALARY_FROM_RUB_RE = re.compile(rf"\bот {_RUB_BOUND}", re.IGNORECASE)
_CEILING_ONLY_TEXT_RE = re.compile(rf"\bдо {_RUB_BOUND}", re.IGNORECASE)
_FX_AMOUNT = r"(\d{1,3}[ _]\d{3}|\d{3,6})"
_FX_RANGE = rf"{_FX_AMOUNT}(?: ?(?:[-–—]|до) ?{_FX_AMOUNT})?"
_SALARY_USD_EUR_RE = re.compile(
    rf"(\$|€|usd|eur) ?{_FX_RANGE}(?!\d)|(?<!\d){_FX_RANGE} ?(\$|€|usd|eur)",
    re.IGNORECASE,
)
_SALARY_SINGLE_RUB_RE = re.compile(
    rf"(?<!\w)(?:({_FULL_RUB})|(\d{{2,3}}) ?({_THOUSANDS})) ?{_RUB_UNIT}",
    re.IGNORECASE,
)
_PAY_CLAUSE = re.compile(
    r"[\n\r;•+!?]|,(?! ?(?i:gross|net|гросс|на руки|до вычета)\b)"
    r"|(?<=\.) (?=[А-ЯЁA-Z]|оклад|зарплат|вилка)"
    r"|\b(?i:и|плюс) (?=(?i:преми|бонус|дмс|оклад|зарплат))"
    r"| (?=(?i:премия|бонус|дмс)\b)",
)
_PAY_LABEL = re.compile(r"\b(?:оклад|зарплат\w*|з/п|вилка|salary)\b")
_SHORT_QUOTE = re.compile(_PAY_LABEL.pattern + r" ?[:—-]? ?(?:от )?$")
_NON_PAY = re.compile(
    r"\b(?:дмс|преми\w*|бонус\w*|обучени\w*|релокаци\w*|страхов\w*|bonus|бюджет на|"
    r"компенсация (?:за|питания|проезда|связи|жилья|спорта|аренды)|"
    r"(?:предыдущ\w*|прошл\w*|текущ\w*) (?:оклад|зарплат\w*|доход))\b"
)
_NON_MONTHLY = re.compile(
    r"(?:\b(?:в|за|per) |/ *)(?:год|час|смену|день|неделю|квартал|year|hour|hr|day|week|annum)\b"
    r"|\b(?:годов\w*|почасов\w*|annual\w*|yearly|hourly)\b"
)
_OTHER_CURRENCY = re.compile(r"\b(?:kzt|byn|тенге|белорусских рублей)\b|₸")

_CITIES: tuple[str, ...] = ("Москва", "Санкт-Петербург", "Новосибирск", "Екатеринбург", "Казань", "Иннополис", "Нижний Новгород")
_HH_VAC_ID_RE = re.compile(r"hh\.(?:ru|kz)/vacancy/(\d{5,12})", re.IGNORECASE)
_TEST_TASK = re.compile(r"тестов\w*\s+задан|нужно\s+выполнить\s+тест", re.IGNORECASE)
_REMOTE_FORMAT_RE = re.compile(r"\b(?:удаленн[а-я]*|удаленк[а-я]*|remote|telecommute)\b")
_HYBRID_FORMAT_RE = re.compile(r"\b(?:гибрид[а-я]*|hybrid)\b")
_HTML_OPEN_TAG_RE = re.compile(r"<html(?:\s|>|/)")


class _HtmlTextStripper(HTMLParser):
    """Линейный разбор HTML в текст без полиномиального backtracking."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)


class _JobPostingHtmlParser(HTMLParser):
    """Извлекает блоки JSON-LD и первый `<title>` за один линейный проход."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._in_ld = False
        self._in_title = False
        self._buf: list[str] = []
        self.ld_blocks: list[str] = []
        self.title: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "script":
            for k, v in attrs:
                if k.lower() == "type" and v is not None and v.split(";", 1)[0].strip().lower() == "application/ld+json":
                    self._in_ld = True
                    self._buf = []
                    break
        elif t == "title" and self.title is None:
            self._in_title = True
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_ld or self._in_title:
            self._buf.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._in_ld or self._in_title:
            self._buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._in_ld or self._in_title:
            self._buf.append(f"&#{name};")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_ld:
            self.ld_blocks.append("".join(self._buf))
            self._in_ld = False
            self._buf = []
        elif t == "title" and self._in_title:
            self.title = "".join(self._buf)
            self._in_title = False
            self._buf = []


def _strip_html_clean(raw: str) -> str:
    parser = _HtmlTextStripper()
    parser.feed(raw or "")
    parser.close()
    return " ".join(html.unescape("".join(parser.parts)).split())


def _looks_like_html_document(text: str) -> bool:
    low = text.lower()
    return (
        "<!doctype html" in low
        or _HTML_OPEN_TAG_RE.search(low) is not None
        or ("<script" in low and "application/ld+json" in low)
    )


def _detect_work_format(text: str, *, job_location_type: str = "") -> str:
    if "TELECOMMUTE" in job_location_type.upper():
        return "remote"
    norm = text.lower().replace("ё", "е")
    if _REMOTE_FORMAT_RE.search(norm):
        return "remote"
    if _HYBRID_FORMAT_RE.search(norm):
        return "hybrid"
    return "office"


def _find_job_posting_node(node: Any) -> dict[str, Any] | None:
    if isinstance(node, dict):
        t = node.get("@type")
        if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
            return node
        graph = node.get("@graph")
        if isinstance(graph, list):
            for item in graph:
                found = _find_job_posting_node(item)
                if found is not None:
                    return found
    elif isinstance(node, list):
        for item in node:
            found = _find_job_posting_node(item)
            if found is not None:
                return found
    return None


def _posting_time(raw: Any, *, deadline: bool = False) -> datetime | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValueError("Некорректная дата JobPosting")
    text = raw.strip()
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?)?",
        text, re.ASCII,
    ):
        raise ValueError("Некорректный формат даты JobPosting")
    dt = parse_iso_dt(text)
    if deadline and len(text) == 10 and dt is not None:
        return dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt


def _salary_amount(raw: Any) -> int | None:
    if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
        return None
    try:
        amount = float(raw)
    except (ValueError, OverflowError):
        return None
    return int(amount) if 1 <= amount <= 2**53 - 1 else None


def _monthly_salary(base: Any, text: str) -> SalaryRange | None:
    if not isinstance(base, dict):
        return None
    value = base.get("value")
    fields = value if isinstance(value, dict) else {"value": value}
    unit = fields.get("unitText") or base.get("unitText")
    if unit and str(unit).strip().upper() != "MONTH":
        return None
    lo = _salary_amount(fields.get("minValue"))
    hi = _salary_amount(fields.get("maxValue"))
    if lo is None and hi is None:
        lo = _salary_amount(fields.get("value"))
    if (lo is None and hi is None) or (lo is not None and hi is not None and lo > hi):
        return None
    gross = not re.search(r"\bна\s+руки\b|(?<![.\w])net\b", text, re.IGNORECASE)
    return SalaryRange(
        from_amount=lo, to_amount=hi, currency=str(base.get("currency") or "RUR").strip().upper(), gross=gross,
    )


def parse_hh_jobposting_html(
    raw_html: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Состояние на момент проверки сохранённой страницы. Статус на сайте может измениться."""
    ref_now = parse_iso_dt(now) or utc_now()
    template_trap_present = "вакансия в архиве" in raw_html.lower()
    posting: dict[str, Any] | None = None
    html_parser = _JobPostingHtmlParser()
    if "<" in raw_html and ">" in raw_html:
        html_parser.feed(raw_html)
        html_parser.close()
    for raw_block in html_parser.ld_blocks:
        block = raw_block.strip()
        if not block:
            continue
        try:
            parsed = json.loads(block)
            posting = _find_job_posting_node(parsed)
        except (ValueError, RecursionError):
            continue
        if posting is not None:
            break

    vid_match = _HH_VAC_ID_RE.search(raw_html)
    fallback_vid = vid_match.group(1) if vid_match else f"html_{hashlib.sha256(raw_html.encode('utf-8')).hexdigest()[:8]}"

    if posting is None:
        fallback_title = (
            _strip_html_clean(html_parser.title)[:120]
            if html_parser.title is not None
            else "Закрытая или нераспознанная страница вакансии"
        )
        vac_closed = Vacancy(
            vacancy_id=fallback_vid,
            employer_id="emp_html_closed",
            employer_name="Неизвестный работодатель",
            title=fallback_title or "Вакансия без JobPosting",
            area="Москва",
            work_format="office",
            professional_role="",
            key_skills=(),
            description="",
            published_at=ref_now,
            archived=True,
        )
        return {
            "status": "CLOSED_NO_JSONLD",
            "is_open": False,
            "valid_through": None,
            "template_archive_trap_ignored": template_trap_present,
            "vacancy": vac_closed,
        }

    ident = posting.get("identifier")
    vid = fallback_vid
    if isinstance(ident, dict) and ident.get("value"):
        vid = str(ident["value"]).strip()
    elif isinstance(ident, (str, int)) and str(ident).strip():
        vid = str(ident).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", vid):
        vid = "html_" + hashlib.sha256(vid.encode("utf-8")).hexdigest()[:32]

    title = _strip_html_clean(str(posting.get("title") or "Вакансия hh.ru"))[:140]
    desc = _strip_html_clean(str(posting.get("description") or ""))
    org = posting.get("hiringOrganization")
    emp_name = (
        _strip_html_clean(str(org.get("name") or "Работодатель"))
        if isinstance(org, dict)
        else "Работодатель"
    )
    emp_id = f"emp_ld_{hashlib.sha256(emp_name.casefold().encode('utf-8')).hexdigest()[:8]}"

    area = "Москва"
    loc = posting.get("jobLocation")
    if isinstance(loc, list) and loc:
        loc = loc[0]
    if isinstance(loc, dict):
        addr = loc.get("address")
        if isinstance(addr, dict) and addr.get("addressLocality"):
            area = _strip_html_clean(str(addr["addressLocality"]))
        elif isinstance(addr, str) and addr.strip():
            area = _strip_html_clean(addr)

    loc_type = str(posting.get("jobLocationType") or "").upper()
    low_all = f"{title} {desc}".lower()
    work_format = _detect_work_format(low_all, job_location_type=loc_type)

    salary = _monthly_salary(posting.get("baseSalary"), low_all)
    valid_raw = posting.get("validThrough")
    pub_dt, valid_dt = None, None
    try:
        pub_dt = _posting_time(posting.get("datePosted"))
        valid_dt = _posting_time(valid_raw, deadline=True)
    except ValueError:
        status = "UNKNOWN_DATES"
    else:
        if valid_dt is not None and valid_dt < ref_now:
            status = "CLOSED_EXPIRED"
        elif pub_dt and valid_dt and pub_dt > valid_dt:
            status = "UNKNOWN_DATES"
        else:
            status = "OPEN"
    is_open = status == "OPEN"

    skills = tuple(sorted(extract_positive_tech_terms(f"{title}\n{desc}", _PARSER_TECH_TERMS, _PARSER_SYNONYM_MAP)))
    vac = Vacancy(
        vacancy_id=vid,
        employer_id=emp_id,
        employer_name=emp_name,
        title=title,
        area=area,
        work_format=work_format,
        professional_role="",
        key_skills=skills,
        description=desc,
        published_at=pub_dt or ref_now,
        salary=salary,
        archived=not is_open,
        has_test=bool(_TEST_TASK.search(desc)),
    )
    return {
        "status": status,
        "is_open": is_open,
        "valid_through": valid_dt.isoformat() if valid_dt is not None else None,
        "template_archive_trap_ignored": template_trap_present and is_open,
        "vacancy": vac,
    }


@dataclass(frozen=True)
class ParsedExternalVacancy:
    vacancy: Vacancy
    source: str
    channel: str
    direct_contacts: tuple[str, ...]
    parsing_warnings: tuple[str, ...]


class TelegramVacancyParser:
    """Парсит неструктурированные посты вакансий из Telegram-каналов."""

    @staticmethod
    def _parse_amount(num_str: str, k_suffix: str | None) -> int:
        val = int(re.sub(r"[\s_]", "", num_str))
        if k_suffix or (val < 1000 and val >= 20):
            return val * 1000
        return val

    @classmethod
    def _pay_clause(cls, clause: str) -> SalaryRange | None:
        gross = any(word in clause for word in ("gross", "до вычета", "гросс"))
        m_fx = _SALARY_USD_EUR_RE.search(clause)
        if m_fx:
            currency = "EUR" if (m_fx[1] or m_fx[6]) in {"€", "eur"} else "USD"
            lo = int((m_fx[2] or m_fx[4]).replace(" ", ""))
            upper = m_fx[3] or m_fx[5]
            hi = int(upper.replace(" ", "")) if upper else None
            if hi is None and clause[:m_fx.start()].endswith("до "):
                return SalaryRange(None, lo, currency, gross)
            return SalaryRange(lo, hi, currency, gross) if hi is None or hi >= lo else None
        m_rng = _SALARY_RANGE_RUB_RE.search(clause)
        if m_rng:
            lo = cls._parse_amount(m_rng[1], m_rng[2])
            hi = cls._parse_amount(m_rng[3], m_rng[4])
            # Без единиц измерения «10–19» и «от 20 до 30» могут описывать график или команду.
            if (
                m_rng[2] or m_rng[4] or len(m_rng[3]) >= 5
                or _SHORT_QUOTE.search(clause[:m_rng.start()])
                or re.match(rf" ?{_RUB_UNIT}", clause[m_rng.end():])
            ):
                return SalaryRange(lo, hi, gross=gross) if lo <= hi else None
        bound = _SALARY_FROM_RUB_RE.search(clause) or _CEILING_ONLY_TEXT_RE.search(clause)
        m_single = _SALARY_SINGLE_RUB_RE.search(clause)
        if bound and (bound[2] or len(bound[1]) >= 5 or _SHORT_QUOTE.search(clause[:bound.start()])):
            amount = cls._parse_amount(bound[1], bound[2])
            if bound.re is _CEILING_ONLY_TEXT_RE:
                return SalaryRange(None, amount, gross=gross)
            return SalaryRange(amount, None, gross=gross)
        elif m_single:
            amount = cls._parse_amount(m_single[1] or m_single[2], m_single[3])
            return SalaryRange(amount, amount, gross=gross)
        return None

    @classmethod
    def monthly_pay(cls, text: str) -> SalaryRange | None:
        # Сравниваем только суммы из одной части объявления. У премии может быть свой gross.
        candidates: set[SalaryRange] = set()
        has_label = False
        normalized = re.sub(r"[ \t\u00a0\u202f]+", " ", text)
        for part in _PAY_CLAUSE.split(normalized):
            clause = part.strip().lower()
            labelled = bool(_PAY_LABEL.search(clause))
            if has_label and not labelled:
                continue
            if _NON_PAY.search(clause) or _NON_MONTHLY.search(clause) or _OTHER_CURRENCY.search(clause):
                continue
            pay = cls._pay_clause(clause)
            if pay is None:
                continue
            if labelled and not has_label:
                candidates.clear()
                has_label = True
            candidates.add(pay)
        # Несколько несовместимых предложений требуют уточнения у работодателя.
        return candidates.pop() if len(candidates) == 1 else None

    def parse_raw_post(
        self,
        raw_text: str,
        *,
        source: str = "telegram",
        channel: str = "tg_jobs",
        post_id: str | None = None,
        published_at: datetime | None = None,
    ) -> ParsedExternalVacancy:
        text = raw_text.strip()
        warnings: list[str] = []
        pub_dt = published_at or utc_now()

        if _looks_like_html_document(text):
            ld = parse_hh_jobposting_html(text, now=pub_dt)
            if not ld["is_open"]:
                warnings.append(f"VACANCY_CLOSED:{ld['status']}")
            return ParsedExternalVacancy(
                vacancy=ld["vacancy"],
                source="hh_html_jsonld",
                channel=channel,
                direct_contacts=(),
                parsing_warnings=tuple(warnings),
            )

        # Заголовок — первая непустая строка без хэштегов
        title = "Вакансия из Telegram"
        for line in text.splitlines():
            clean = re.sub(r"#\S+", "", line).strip(" •-—\t*_:")
            if len(clean) >= 5:
                title = clean[:120]
                break

        # Компания
        emp_name = channel.lstrip("@") or "Telegram Employer"
        m_comp = _COMPANY_LINE_RE.search(text)
        if m_comp:
            emp_name = m_comp.group(1).strip()
        else:
            m_in = _IN_COMPANY_RE.search(title)
            if m_in:
                cand_name = m_in.group(1).strip()
                if cand_name.lower() not in {"москве", "команду", "проект", "штат", "офис"}:
                    emp_name = cand_name

        # Формат и город
        low = text.lower()
        work_format = _detect_work_format(text)

        area = "Москва"
        found_city = False
        for city in _CITIES:
            if city.lower() in low or city.lower()[:5] in low:
                area = city
                found_city = True
                break
        if not found_city and work_format != "remote":
            warnings.append("AREA_DEFAULTED_TO_MOSCOW")

        salary = self.monthly_pay(text)
        if salary is None:
            warnings.append("SALARY_NOT_FOUND")

        # Стек и тест
        skills = tuple(sorted(extract_positive_tech_terms(text, _PARSER_TECH_TERMS, _PARSER_SYNONYM_MAP)))
        has_test = bool(_TEST_TASK.search(low))

        # Прямые контакты HR (исключая имя самого канала)
        contacts: list[str] = []
        for em in _EMAIL_RE.findall(text):
            if em not in contacts:
                contacts.append(em)
        for handle in _TG_HANDLE_RE.findall(text):
            if handle.lower() != channel.lower() and handle not in contacts:
                contacts.append(handle)
        if not contacts:
            warnings.append("NO_DIRECT_CONTACTS")

        digest = hashlib.sha256(f"{source}|{channel}|{post_id or text}".encode()).hexdigest()[:8]
        safe_src = re.sub(r"[^a-z0-9_]", "", source.lower()) or "ext"
        emp_digest = hashlib.sha256(emp_name.lower().encode("utf-8")).hexdigest()[:8]
        vacancy = Vacancy(
            vacancy_id=f"ext_{safe_src}_{digest}",
            employer_id=f"emp_{safe_src}_{emp_digest}",
            employer_name=emp_name,
            title=title,
            area=area,
            work_format=work_format,
            professional_role="Программист, разработчик",
            key_skills=skills,
            description=text,
            published_at=pub_dt,
            salary=salary,
            has_test=has_test,
        )
        return ParsedExternalVacancy(
            vacancy=vacancy,
            source=source,
            channel=channel,
            direct_contacts=tuple(contacts),
            parsing_warnings=tuple(warnings),
        )


@dataclass(frozen=True)
class RedFlagFinding:
    code: str
    severity: str  # "info" | "warning" | "high"
    evidence: str
    question_to_ask: str


@dataclass(frozen=True)
class VacancyRedFlagReport:
    vacancy_id: str
    risk_score: float
    risk_level: str  # "LOW" | "MEDIUM" | "HIGH"
    findings: list[RedFlagFinding]


_RED_FLAG_RULES: tuple[tuple[str, str, float, re.Pattern[str], str], ...] = (
    (
        "UNPAID_OVERTIME_BURNOUT",
        "high",
        0.28,
        re.compile(r"(переработк\w*|горящ\w*\s+дедлайн|24/7|ненормирован\w*\s+граф|стрессоустойчив\w*\s+к\s+аврал)", re.IGNORECASE),
        "Как часто в команде случаются переработки и как они компенсируются?",
    ),
    (
        "GREY_SALARY_RISK",
        "high",
        0.30,
        re.compile(r"(зп\s+в\s+конверт|сер\w+\s+зарплат|выплат\w+\s+в\s+крипт|неофициальн\w+\s+оформлен)", re.IGNORECASE),
        "Какой формат оформления предусмотрен и является ли доход полностью белым?",
    ),
    (
        "MULTI_ROLE_HYDRA",
        "warning",
        0.18,
        re.compile(r"(и\s+за\s+себя\s+и\s+за|человек[- ]оркестр|full[- ]?cycle\s+devops\s+qa|совмещение\s+ролей)", re.IGNORECASE),
        "Как распределяются зоны ответственности между разработкой, QA и DevOps?",
    ),
    (
        "UNPAID_HEAVY_TEST_TASK",
        "warning",
        0.16,
        re.compile(r"(тестовое\s+на\s+(?:недел|3[- ]5\s+дн|20\+\s*час)|неоплачиваем\w*\s+пилот|боевую\s+задачу\s+как\s+тест)", re.IGNORECASE),
        "Сколько часов заложено на тестовое задание и предусмотрена ли оплата при объёме > 4 часов?",
    ),
    (
        "TOXIC_FAMILY_CULTURE",
        "warning",
        0.14,
        re.compile(r"(мы\s+—?\s*семья|как\s+большая\s+семья|без\s+нытья|жесткий\s+прессинг|супер[- ]?геро\w*)", re.IGNORECASE),
        "Как в команде устроена обратная связь, ревью и отношение к праву на отдых после рабочего дня?",
    ),
    (
        "PAYMENT_FROM_CANDIDATE",
        "high",
        0.45,
        re.compile(
            r"(оплат(?:ить|ите)\s+(?:рассмотрение|обучение|стажировку|медосмотр|форму)|взнос\s+за\s+рассмотрение|переведите\s+на\s+карту|предоплата\s+от\s+кандидата)",
            re.IGNORECASE,
        ),
        "Почему от кандидата запрашиваются денежные средства (законный найм не требует оплаты)?",
    ),
    (
        "GHOST_RESERVE_POOL",
        "warning",
        0.20,
        re.compile(r"(кадровый\s+резерв|в\s+базу\s+резюме|потенциальные\s+проекты|набор\s+в\s+пул)", re.IGNORECASE),
        "Это открытая позиция с бюджетом и сроком выхода или сбор резерва на будущее?",
    ),
    (
        "SALARY_HISTORY_QUESTION",
        "warning",
        0.14,
        re.compile(
            r"(предыдущ\w*\s+(?:зарплат\w*|оклад\w*|доход\w*)|текущ\w*\s+(?:зарплат\w*|оклад\w*)|"
            r"справк\w*\s+2-?ндфл\s+(?:до|для)\s+оффер|salary\s+history|"
            r"current\s+(?:salary|compensation)|previous\s+(?:salary|compensation))",
            re.IGNORECASE,
        ),
        "Компенсация определяется бюджетом роли, а не прошлым окладом (практика EU Pay Transparency) — какой диапазон заложен в бюджет?",
    ),
)


class VacancyRedFlagDetector:
    """9-факторный детектор скрытых рисков вакансии (паттерн HHBro + ТК РФ ст. 3/64 + EU Pay Transparency)."""

    def analyze(
        self,
        vacancy: Vacancy,
        *,
        ai_jd: dict[str, Any] | None = None,
        as_of: date | datetime | None = None,
    ) -> VacancyRedFlagReport:
        text = f"{vacancy.title}\n{vacancy.description}"
        findings: list[RedFlagFinding] = []
        raw_score = 0.0

        for code, severity, weight, rx, question in _RED_FLAG_RULES:
            m = rx.search(text)
            if m:
                raw_score += weight
                findings.append(
                    RedFlagFinding(
                        code=code,
                        severity=severity,
                        evidence=m.group(0),
                        question_to_ask=question,
                    )
                )

        if vacancy.salary is None:
            pay = TelegramVacancyParser.monthly_pay(vacancy.description or vacancy.title)
            if pay and pay.from_amount is None and pay.to_amount is not None:
                raw_score += 0.10
                findings.append(
                    RedFlagFinding(
                        code="CEILING_ONLY_SALARY_FORK",
                        severity="warning",
                        evidence=f"to_only={pay.to_amount} {pay.currency}",
                        question_to_ask="Указан только потолок «до …» без минимального оклада «от» — какая базовая сумма гарантирована на старте?",
                    )
                )
            else:
                raw_score += 0.08
                findings.append(
                    RedFlagFinding(
                        code="VAGUE_COMPENSATION_NO_FORK",
                        severity="info",
                        evidence="salary=None",
                        question_to_ask="Какой ориентировочный диапазон компенсации (net/gross) заложен в бюджет роли?",
                    )
                )
        else:
            if vacancy.salary.from_amount is None and vacancy.salary.to_amount is not None:
                raw_score += 0.10
                findings.append(
                    RedFlagFinding(
                        code="CEILING_ONLY_SALARY_FORK",
                        severity="warning",
                        evidence=f"to_only={vacancy.salary.to_amount} {vacancy.salary.currency}",
                        question_to_ask="Указана только верхняя граница «до …» без минимального оклада «от» — какая гарантированная базовая часть заложена на старте?",
                    )
                )
            if vacancy.salary.currency.upper() in {"RUR", "RUB"}:
                basis = "gross" if vacancy.salary.gross else "net"
                s_lo = as_gross(vacancy.salary.from_amount, basis) if vacancy.salary.from_amount is not None else None
                s_hi = as_gross(vacancy.salary.to_amount, basis) if vacancy.salary.to_amount is not None else None
                mrot_rub, mrot_year = mrot_info_for_date(as_of if as_of is not None else vacancy.published_at)
                if (s_lo is not None and 0 < s_lo < mrot_rub) or (s_hi is not None and 0 < s_hi < mrot_rub):
                    raw_score += 0.35
                    findings.append(
                        RedFlagFinding(
                            code=f"BELOW_MROT_{mrot_year}",
                            severity="high",
                            evidence=f"salary={s_lo}..{s_hi}",
                            question_to_ask=(
                                f"Указанная сумма ниже МРОТ {mrot_year} ({mrot_rub:,} ₽) — это неполная ставка или опечатка?"
                            ).replace(",", " "),
                        )
                    )
                if s_lo and s_hi and s_lo > 0 and s_hi > s_lo * 3.5:
                    raw_score += 0.14
                    findings.append(
                        RedFlagFinding(
                            code="WIDE_SALARY_FORK",
                            severity="warning",
                            evidence=f"ratio={s_hi / s_lo:.2f}x",
                            question_to_ask="Вилка шире 3.5× — какой реалистичный диапазон заложен именно под ваш грейд?",
                        )
                    )

        for sig in detect_tk_rf_risk_signals(text):
            if sig.startswith("TK_RF_ADVISORY:"):
                raw_score += 0.22
                findings.append(
                    RedFlagFinding(
                        code="TK_RF_DISCRIMINATORY_MARKER",
                        severity="high",
                        evidence=sig,
                        question_to_ask="Уточните, связаны ли указанные критерии с законными требованиями профессии (ТК РФ ст. 3, 64)?",
                    )
                )

        if ai_jd is None:
            ai_jd = detect_ai_inflated_vacancy(vacancy)
        if ai_jd["ai_inflated"]:
            raw_score += 0.06
            findings.append(
                RedFlagFinding(
                    code="AI_INFLATED_UNICORN_JD",
                    severity="info",
                    evidence=f"tech={ai_jd['tech_count']}, domains={','.join(ai_jd['domains_hit'])}",
                    question_to_ask="В описании перечислено много инструментов из разных доменов — какие 3–4 навыка реально критичны в первые 3 месяца?",
                )
            )

        risk_score = round(min(1.0, raw_score), 4)
        level = "HIGH" if risk_score >= 0.45 else ("MEDIUM" if risk_score >= 0.20 else "LOW")
        return VacancyRedFlagReport(
            vacancy_id=vacancy.vacancy_id,
            risk_score=risk_score,
            risk_level=level,
            findings=findings,
        )


@dataclass(frozen=True)
class KanbanCard:
    vacancy_id: str
    employer_id: str
    state: str
    resume_id: str | None
    judge_score: float | None
    age_hours: float


@dataclass(frozen=True)
class FollowUpReminder:
    vacancy_id: str
    code: str
    urgency: str  # "HIGH" | "MEDIUM" | "LOW"
    age_hours: float
    message: str
    suggested_reply: str


@dataclass(frozen=True)
class KanbanBoard:
    columns: dict[str, list[KanbanCard]]
    reminders: list[FollowUpReminder]
    total_cards: int


_COLUMN_MAP: dict[ApplicationState, str] = {
    ApplicationState.DISCOVERED: "TO_REVIEW",
    ApplicationState.DRAFTED: "TO_REVIEW",
    ApplicationState.AWAITING_APPROVAL: "TO_REVIEW",
    ApplicationState.PAUSED_HUMAN_ACTION: "TO_REVIEW",
    ApplicationState.COOLDOWN_DEFERRED: "TO_REVIEW",
    ApplicationState.APPROVED: "APPLIED",
    ApplicationState.SUBMITTED: "APPLIED",
    ApplicationState.UNCERTAIN: "APPLIED",
    ApplicationState.VIEWED: "ENGAGED",
    ApplicationState.CHAT_AI_FOLLOWUP: "ENGAGED",
    ApplicationState.INVITED: "INVITED",
    ApplicationState.HARD_FILTERED: "CLOSED",
    ApplicationState.TIER1_REJECTED: "CLOSED",
    ApplicationState.JUDGE_REJECTED: "CLOSED",
    ApplicationState.REJECTED: "CLOSED",
    ApplicationState.WITHDRAWN: "CLOSED",
}


class KanbanTrackerEngine:
    """Канбан-трекер откликов с SLA-напоминаниями (паттерн «Сопровод» + JobRemind)."""

    def build_board(
        self,
        records: Sequence[ApplicationRecord],
        *,
        now: datetime | None = None,
    ) -> KanbanBoard:
        ref = now or utc_now()
        columns: dict[str, list[KanbanCard]] = {
            "TO_REVIEW": [],
            "APPLIED": [],
            "ENGAGED": [],
            "INVITED": [],
            "CLOSED": [],
        }
        reminders: list[FollowUpReminder] = []

        for rec in records:
            col = _COLUMN_MAP.get(rec.state, "CLOSED")
            age_h = max(0.0, (ref - rec.updated_at).total_seconds() / 3600.0)
            columns[col].append(
                KanbanCard(
                    vacancy_id=rec.vacancy_id,
                    employer_id=rec.employer_id,
                    state=rec.state.value,
                    resume_id=rec.resume_id,
                    judge_score=rec.judge_score,
                    age_hours=round(age_h, 1),
                )
            )
            if rec.state is ApplicationState.CHAT_AI_FOLLOWUP and age_h > 0.25:
                reminders.append(
                    FollowUpReminder(
                        vacancy_id=rec.vacancy_id,
                        code="URGENT_CHAT_SLA",
                        urgency="HIGH",
                        age_hours=round(age_h, 1),
                        message=f"Чат ждёт ответа {age_h * 60:.0f} мин (> 15 мин SLA).",
                        suggested_reply="Подготовьте быстрый проверенный ответ через `hh-agent chat-draft`.",
                    )
                )
            elif rec.state is ApplicationState.VIEWED and age_h >= 72.0:
                reminders.append(
                    FollowUpReminder(
                        vacancy_id=rec.vacancy_id,
                        code="FOLLOWUP_AFTER_VIEW",
                        urgency="MEDIUM",
                        age_hours=round(age_h, 1),
                        message=f"Резюме просмотрено {age_h / 24.0:.1f} дн. назад без ответа.",
                        suggested_reply="Здравствуйте! Вижу, что вы посмотрели мой отклик. Подскажите, пожалуйста, актуальна ли позиция и готов ли ответить на уточняющие вопросы?",
                    )
                )
            elif rec.state is ApplicationState.SUBMITTED and age_h >= 168.0:
                reminders.append(
                    FollowUpReminder(
                        vacancy_id=rec.vacancy_id,
                        code="STALE_NO_RESPONSE_CHECK",
                        urgency="LOW",
                        age_hours=round(age_h, 1),
                        message=f"Нет ответа {age_h / 24.0:.1f} дн. после отправки.",
                        suggested_reply="Проверьте, не ушла ли вакансия в архив; используйте как right-censored исход.",
                    )
                )
            elif rec.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.PAUSED_HUMAN_ACTION} and age_h >= 24.0:
                reminders.append(
                    FollowUpReminder(
                        vacancy_id=rec.vacancy_id,
                        code="PENDING_HITL_DECAY",
                        urgency="MEDIUM",
                        age_hours=round(age_h, 1),
                        message=f"Карточка ожидает решения человека {age_h:.1f} ч (риск опоздания к первой волне).",
                        suggested_reply="Проверьте карточку и подтвердите или снимите её с очереди.",
                    )
                )

        return KanbanBoard(columns=columns, reminders=reminders, total_cards=len(records))

    @staticmethod
    def render_kanban_html(board: KanbanBoard) -> str:
        """Автономная офлайн HTML-доска без внешних CDN/JS (полное экранирование XSS)."""
        def esc(s: object) -> str:
            return html.escape(str(s), quote=True)
        col_html_parts: list[str] = []
        for col_name, cards in board.columns.items():
            items = "".join(
                f"<div class=\"card\"><strong>{esc(c.vacancy_id)}</strong>"
                f"<div class=\"meta\">{esc(c.employer_id)} · {esc(c.state)}</div>"
                f"<div class=\"meta\">slot={esc(c.resume_id or '-')} · score={esc(c.judge_score if c.judge_score is not None else '-')} · {c.age_hours:.1f}ч</div></div>"
                for c in cards
            ) or "<div class=\"empty\">пусто</div>"
            col_html_parts.append(
                f"<section class=\"col\"><h2>{esc(col_name)} ({len(cards)})</h2>{items}</section>"
            )

        rem_html = "".join(
            f"<li><strong>[{esc(r.urgency)}] {esc(r.code)}</strong> ({esc(r.vacancy_id)}): {esc(r.message)} — <em>{esc(r.suggested_reply)}</em></li>"
            for r in board.reminders
        ) or "<li>Просроченных напоминаний нет.</li>"

        return (
            "<!DOCTYPE html>\n<html lang=\"ru\"><head><meta charset=\"utf-8\">"
            "<title>hh-agent Kanban Board</title>"
            "<style>"
            "body{font-family:system-ui,-apple-system,sans-serif;margin:16px;background:#f5f6f8;color:#111;}"
            ".grid{display:grid;grid-template-columns:repeat(5,minmax(190px,1fr));gap:12px;overflow-x:auto;}"
            ".col{background:#fff;border:1px solid #d9dde3;border-radius:8px;padding:10px;}"
            "h2{font-size:0.95rem;margin:0 0 10px 0;}"
            ".card{border:1px solid #e5e7eb;border-radius:6px;padding:8px;margin-bottom:8px;background:#fafbfc;}"
            ".meta,.empty{font-size:0.8rem;color:#555;margin-top:4px;}"
            ".rem{background:#fff;border:1px solid #d9dde3;border-radius:8px;padding:12px;margin-top:16px;}"
            "</style></head><body>"
            f"<h1>hh-agent Kanban ({board.total_cards})</h1>"
            f"<div class=\"grid\">{''.join(col_html_parts)}</div>"
            f"<div class=\"rem\"><h2>Напоминания ({len(board.reminders)})</h2><ul>{rem_html}</ul></div>"
            "</body></html>\n"
        )
