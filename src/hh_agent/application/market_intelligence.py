"""Рыночная аналитика, честная репутация работодателя, 6-мерный A–F scorecard и сравнение офферов.

Объединяет SOTA-решения из `KonkovDV/fsp-talent` (`reputation.py`, `market.py`, `contact_scope.py`,
`offer_perks.py`) и `santifer/career-ops` (многомерная рубрика A–F) на чистом Python 3.12+ stdlib:
- `compute_employer_responsiveness()` — нижняя граница Уилсона (`z=1.64`) за 90 дней с right-censoring `<7д`;
- `compute_salary_quartiles()` — рыночные квартили net RUB (порог `MIN_CELL=5`), `fork_span > 3.5x`,
  проверка календарный МРОТ (28 935 ₽ с 01.01.2027, 357-ФЗ, 27 093 ₽ в 2026 году) и флагов `below_market` / `suspicious`;
- `compute_funnel_pulse()` — динамика личной воронки кандидата (текущее окно vs предыдущее);
- `select_contact_scope()` — выборочное раскрытие каналов связи (152-ФЗ ст. 5 ч. 5);
- `score_vacancy_multidim()` — 6-факторная рубрика `1..5` (`A..F`) с учётом `SKILL_IMPLIES`, `RELOCATION_CITY_CREDIT`
  и `HH8ReaderDigitalTwin`;
- `compare_offers()` — ранжированная таблица сравнения офферов/вакансий с `neighbor_edge`.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    Vacancy,
    utc_now,
)
from hh_agent.domain.salary_tax import MROT_2026_GROSS_RUB, mrot_for_date

from .hh_engine_twin import HH8ReaderDigitalTwin
from .radar_tools import VacancyRedFlagDetector
from .skill_graph import (
    build_candidate_skill_trust,
    explain_neighbor_edge,
    score_directed_skill_coverage,
)

WIDE_FORK_RATIO: Final[float] = 3.5
RELOCATION_CITY_CREDIT: Final[float] = 0.70
MIN_CELL: Final[int] = 5
WILSON_Z: Final[float] = 1.64
CONTACT_CHANNELS: Final[tuple[str, ...]] = ("email", "telegram", "phone", "github")
OFFER_PERKS: Final[dict[str, str]] = {
    "dms": "ДМС",
    "learning": "Бюджет на обучение",
    "equipment": "Техника",
    "remote_stipend": "Компенсация рабочего места",
    "bonus": "Годовой бонус",
    "equity": "Опцион",
}


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _wilson_lower(successes: int, total: int, z: float = WILSON_Z) -> float:
    if total <= 0:
        return 0.0
    p = max(0.0, min(1.0, successes / total))
    z2 = z * z
    denom = 1.0 + z2 / total
    center = p + z2 / (2.0 * total)
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
    return max(0.0, min(1.0, (center - margin) / denom))


def compute_employer_responsiveness(
    applications: Sequence[tuple[datetime, datetime | None]],
    *,
    now: datetime | None = None,
    window_days: int = 90,
    react_days: int = 7,
) -> dict[str, Any]:
    """Оценивает отзывчивость компании по парам `(created_at, viewed_at)` с right-censoring свежих `<react_days`."""
    ref = _aware(now) or utc_now()
    since = ref - timedelta(days=window_days)
    limit = timedelta(days=react_days)

    counted: list[tuple[datetime, datetime | None]] = []
    for made_raw, seen_raw in applications:
        made = _aware(made_raw)
        seen = _aware(seen_raw)
        if made is None or made < since:
            continue
        if seen is not None or (ref - made) >= limit:
            counted.append((made, seen))

    n = len(counted)
    out: dict[str, Any] = {
        "n": n,
        "window_days": window_days,
        "within_days": react_days,
    }
    if n < MIN_CELL:
        out["shown"] = False
        out["note"] = "мало данных"
        return out

    fast = sum(1 for made, seen in counted if seen is not None and (seen - made) <= limit)
    waits = [(seen - made).total_seconds() / 86400.0 for made, seen in counted if seen is not None]
    out["shown"] = True
    out["count"] = fast
    out["wilson_lower"] = round(_wilson_lower(fast, n), 3)
    out["median_days"] = round(statistics.median(waits), 1) if waits else None
    return out


def _percentile(ordered: list[int], q: float) -> int:
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return round(ordered[lo] * (1.0 - (pos - lo)) + ordered[hi] * (pos - lo))


def compute_salary_quartiles(
    vacancies: Sequence[Vacancy],
    *,
    candidate_target_rub: int | None = None,
    as_of: date | datetime | None = None,
) -> dict[str, Any]:
    """Считает рыночные квартили net RUB (при `n >= 5`) и выявляет широкие/ниже-МРОТ вилки."""
    midpoints: list[int] = []
    wide_fork_ids: list[str] = []
    below_mrot_ids: list[str] = []
    pub_dates = [v.published_at for v in vacancies if v.published_at is not None]
    mrot_ref = as_of if as_of is not None else (max(pub_dates) if pub_dates else None)
    effective_mrot = mrot_for_date(mrot_ref)

    for vac in vacancies:
        sal = vac.salary
        if sal is None or sal.currency.upper() not in {"RUR", "RUB"}:
            continue
        gross_lo = sal.from_amount
        gross_hi = sal.to_amount
        if (gross_lo is not None and 0 < gross_lo < effective_mrot) or (
            gross_hi is not None and 0 < gross_hi < effective_mrot
        ):
            below_mrot_ids.append(vac.vacancy_id)
        if gross_lo and gross_hi and gross_lo > 0 and gross_hi > gross_lo * WIDE_FORK_RATIO:
            wide_fork_ids.append(vac.vacancy_id)

        net_lo = sal.net_from()
        net_hi = sal.net_to()
        if net_lo and net_hi and net_hi >= net_lo:
            midpoints.append(round((net_lo + net_hi) / 2))
        elif net_lo and net_lo > 0:
            midpoints.append(net_lo)
        elif net_hi and net_hi > 0:
            midpoints.append(net_hi)

    result: dict[str, Any] = {
        "n": len(midpoints),
        "mrot_2026_gross_rub": MROT_2026_GROSS_RUB,
        "effective_mrot_gross_rub": effective_mrot,
        "wide_fork_ratio": WIDE_FORK_RATIO,
        "wide_fork_ids": sorted(wide_fork_ids),
        "below_mrot_ids": sorted(below_mrot_ids),
        "below_market_ids": [],
        "suspicious_ids": [],
    }
    if len(midpoints) < MIN_CELL:
        result["shown"] = False
        result["note"] = "мало данных"
        result["candidate_band"] = None
        return result

    ordered = sorted(midpoints)
    p25 = _percentile(ordered, 0.25)
    median = _percentile(ordered, 0.50)
    p75 = _percentile(ordered, 0.75)

    below_market: list[str] = []
    suspicious: list[str] = []
    for vac in vacancies:
        sal = vac.salary
        if sal is None or sal.currency.upper() not in {"RUR", "RUB"}:
            continue
        net_lo = sal.net_from()
        net_hi = sal.net_to()
        if net_lo and net_lo > median * 3:
            suspicious.append(vac.vacancy_id)
        elif net_hi and net_hi * 2 < median:
            below_market.append(vac.vacancy_id)

    band: str | None = None
    if candidate_target_rub and candidate_target_rub > 0:
        if candidate_target_rub < p25:
            band = "below_p25"
        elif candidate_target_rub < median:
            band = "below_median"
        elif candidate_target_rub <= p75:
            band = "through_p75"
        else:
            band = "above_p75"

    result.update(
        {
            "shown": True,
            "p25_net_rub": p25,
            "median_net_rub": median,
            "p75_net_rub": p75,
            "candidate_band": band,
            "below_market_ids": sorted(below_market),
            "suspicious_ids": sorted(suspicious),
        }
    )
    return result


_SECTOR_KEYWORDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("fintech", ("финтех", "fintech", "банк", "платёж", "платеж", "эквайринг", "брокер", "трейдинг")),
    ("hrtech", ("hrtech", "hr-tech", "рекрутмент", "подбор персонала", "ats", "talantix", "hrm")),
    ("healthtech", ("healthtech", "medtech", "телемедицин", "клиник", "фарма", "биоинформат", "медицин")),
    ("ecommerce", ("e-com", "ecom", "маркетплейс", "ритейл", "retail", "интернет-магазин", "доставк")),
    ("ai_ml_platform", ("llm", "ии-агент", "ai-агент", "mcp", "rag", "nlp", "mlops", "нейросет", "machine learning")),
    ("telecom_cloud", ("телеком", "облачн", "cloud", "k8s", "kubernetes", "инфраструктур", "cdn")),
    ("industrial_erp", ("1с", "erp", "промышлен", "логистик", "производств", "нефтегаз", "энергетик")),
)


def classify_vacancy_sector(vacancy: Vacancy) -> str:
    """Детерминированно определяет отрасль вакансии по заголовку, описанию и навыкам."""
    haystack = (
        f"{vacancy.title}\n{vacancy.employer_name}\n{vacancy.description}\n{' '.join(vacancy.key_skills)}"
    ).casefold()
    for sector, keywords in _SECTOR_KEYWORDS:
        if any(kw in haystack for kw in keywords):
            return sector
    return "general_it"


def compute_sector_arbitrage(
    vacancies: Sequence[Vacancy],
    *,
    baseline_sector: str | None = None,
    min_cell: int = 3,
    as_of: date | datetime | None = None,
) -> dict[str, Any]:
    """Сравнивает медиану net RUB по отраслям внутри переданной выборки (k-анонимность `min_cell`)."""
    eff_min_cell = max(1, int(min_cell))
    pub_dates = [v.published_at for v in vacancies if v.published_at is not None]
    mrot_ref = as_of if as_of is not None else (max(pub_dates) if pub_dates else None)
    effective_mrot = mrot_for_date(mrot_ref)

    buckets: dict[str, list[int]] = {}
    all_midpoints: list[int] = []
    for vac in vacancies:
        sal = vac.salary
        if sal is None or sal.currency.upper() not in {"RUR", "RUB"}:
            continue
        net_lo = sal.net_from()
        net_hi = sal.net_to()
        mid: int | None = None
        if net_lo and net_hi and net_hi >= net_lo:
            mid = round((net_lo + net_hi) / 2)
        elif net_lo and net_lo > 0:
            mid = net_lo
        elif net_hi and net_hi > 0:
            mid = net_hi
        if mid is None or mid <= 0:
            continue
        sector = classify_vacancy_sector(vac)
        buckets.setdefault(sector, []).append(mid)
        all_midpoints.append(mid)

    qualified: dict[str, dict[str, int]] = {}
    under: list[str] = []
    for sector, vals in sorted(buckets.items()):
        if len(vals) < eff_min_cell:
            under.append(sector)
            continue
        ordered = sorted(vals)
        qualified[sector] = {
            "n": len(ordered),
            "p25_net_rub": _percentile(ordered, 0.25),
            "median_net_rub": _percentile(ordered, 0.50),
            "p75_net_rub": _percentile(ordered, 0.75),
            "effective_mrot_gross_rub": effective_mrot,
        }

    reference_sector: str | None = None
    if baseline_sector and baseline_sector in qualified:
        reference_sector = baseline_sector
    elif "general_it" in qualified:
        reference_sector = "general_it"
    elif qualified:
        reference_sector = min(qualified.keys(), key=lambda s: (-qualified[s]["n"], s))

    reference_median: int | None = None
    if reference_sector is not None:
        reference_median = qualified[reference_sector]["median_net_rub"]
    elif len(all_midpoints) >= eff_min_cell:
        reference_median = _percentile(sorted(all_midpoints), 0.50)

    opportunities: list[dict[str, Any]] = []
    if reference_median is not None and reference_median > 0:
        for sector, stats in qualified.items():
            if sector == reference_sector:
                continue
            med = stats["median_net_rub"]
            if med > reference_median:
                premium_rub = med - reference_median
                opportunities.append(
                    {
                        "sector": sector,
                        "n": stats["n"],
                        "median_net_rub": med,
                        "premium_net_rub": premium_rub,
                        "premium_pct": round((premium_rub / reference_median) * 100.0, 1),
                    }
                )
        opportunities.sort(key=lambda item: (-int(item["premium_net_rub"]), str(item["sector"])))

    return {
        "shown": bool(qualified),
        "data_origin": "input_batch_only",
        "min_cell": eff_min_cell,
        "effective_mrot_gross_rub": effective_mrot,
        "reference_sector": reference_sector,
        "reference_median_net_rub": reference_median,
        "sectors": qualified,
        "under_threshold_sectors": sorted(under),
        "opportunities": opportunities,
        "note": "Расчёт отражает только переданную выборку вакансий и не является статистикой рынка РФ.",
    }


def compute_funnel_pulse(
    records: Sequence[ApplicationRecord],
    *,
    now: datetime | None = None,
    days: int = 30,
) -> dict[str, Any]:
    """Сравнивает личную воронку кандидата за последние `days` дней против предыдущих `days`."""
    ref = _aware(now) or utc_now()
    cur_start = ref - timedelta(days=days)
    prev_start = cur_start - timedelta(days=days)

    def _bucket(start: datetime, end: datetime) -> dict[str, Any]:
        submitted = viewed = invited = rejected = 0
        for rec in records:
            ts = _aware(rec.submitted_at or rec.updated_at or rec.created_at)
            if ts is None or not (start <= ts < end):
                continue
            if rec.state in {
                ApplicationState.SUBMITTED,
                ApplicationState.UNCERTAIN,
                ApplicationState.VIEWED,
                ApplicationState.CHAT_AI_FOLLOWUP,
                ApplicationState.INVITED,
                ApplicationState.REJECTED,
            }:
                submitted += 1
            if rec.state in {
                ApplicationState.VIEWED,
                ApplicationState.CHAT_AI_FOLLOWUP,
                ApplicationState.INVITED,
            }:
                viewed += 1
            if rec.state is ApplicationState.INVITED:
                invited += 1
            elif rec.state is ApplicationState.REJECTED:
                rejected += 1
        return {
            "submitted": submitted,
            "viewed": viewed,
            "invited": invited,
            "rejected": rejected,
            "view_rate": round(viewed / submitted, 3) if submitted else 0.0,
            "invite_rate": round(invited / submitted, 3) if submitted else 0.0,
        }

    return {
        "days": days,
        "current": _bucket(cur_start, ref + timedelta(seconds=1)),
        "previous": _bucket(prev_start, cur_start),
    }


def select_contact_scope(
    profile: CandidateProfile,
    channels: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Выборочное раскрытие контактов на отклик (152-ФЗ ст. 5 ч. 5 минимизация)."""
    available_map: dict[str, str] = {
        "email": profile.email.strip(),
        "telegram": profile.telegram.strip(),
        "phone": profile.phone.strip(),
        "github": "",
    }
    filled = [ch for ch in CONTACT_CHANNELS if available_map.get(ch)]
    if channels is None:
        shared = list(filled)
    else:
        wanted = {c.strip().lower() for c in channels if c.strip()}
        shared = [ch for ch in filled if ch in wanted]
    omitted = [ch for ch in filled if ch not in shared]
    contacts: dict[str, str | None] = {
        ch: (available_map[ch] if ch in shared else None)
        for ch in CONTACT_CHANNELS
    }
    return {
        "shared_channels": shared,
        "omitted_channels": omitted,
        "contacts": contacts,
    }


@dataclass(frozen=True)
class MultiDimScorecard:
    vacancy_id: str
    title: str
    employer_name: str
    overall_5: float
    grade: str  # A | B | C | D | F
    net_monthly_rub: int | None
    effective_hourly_rub: int | None
    dimensions: dict[str, float]
    factors: tuple[tuple[str, str, float], ...]
    red_flag_level: str
    red_flag_codes: tuple[str, ...]
    directed_missing_skills: tuple[str, ...]
    directed_implied_skills: dict[str, tuple[str, float]]


_DIM_WEIGHTS: Final[dict[str, float]] = {
    "directed_skills": 0.30,
    "compensation": 0.20,
    "format_location": 0.15,
    "safety_health": 0.15,
    "hh_8_readers": 0.12,
    "effort_ev": 0.08,
}
_DIM_LABELS: Final[dict[str, str]] = {
    "directed_skills": "Направленный стек навыков",
    "compensation": "Компенсация (Net НДФЛ)",
    "format_location": "Формат и локация",
    "safety_health": "Безопасность и отсутствие red flags",
    "hh_8_readers": "Выживаемость (8-Reader Twin)",
    "effort_ev": "Окупаемость усилий (EV)",
}


def _letter_grade(score_5: float) -> str:
    if score_5 >= 4.2:
        return "A"
    if score_5 >= 3.5:
        return "B"
    if score_5 >= 2.8:
        return "C"
    if score_5 >= 2.1:
        return "D"
    return "F"


def score_vacancy_multidim(
    vacancy: Vacancy,
    profile: CandidateProfile,
    *,
    relocation_ready: bool = False,
    market_median_rub: int | None = None,
    policy: ApplicationPolicy | None = None,
    now: datetime | None = None,
) -> MultiDimScorecard:
    """6-мерная оценка вакансии (шкала 1.0–5.0, грейд A–F, стиль `career-ops`)."""
    ref = _aware(now) or utc_now()
    trust = build_candidate_skill_trust(profile)
    cov = score_directed_skill_coverage(vacancy.key_skills, trust)
    d_skills = 1.0 + 4.0 * cov.weighted_score

    # Компенсация (net monthly RUB с учётом прогрессивного НДФЛ)
    target = next((s.desired_salary_rub for s in profile.resume_slots if s.desired_salary_rub), None)
    net_mid: int | None = None
    if vacancy.salary is not None and vacancy.salary.currency.upper() in {"RUR", "RUB"}:
        nlo = vacancy.salary.net_from()
        nhi = vacancy.salary.net_to()
        net_mid = round((nlo + nhi) / 2) if nlo and nhi and nhi >= nlo else nlo or nhi
    ref_salary = target or market_median_rub
    if net_mid is None:
        d_comp = 2.8
    elif vacancy.salary and vacancy.salary.from_amount and 0 < vacancy.salary.from_amount < mrot_for_date(now or vacancy.published_at):
        d_comp = 1.0
    elif ref_salary and ref_salary > 0:
        ratio = net_mid / ref_salary
        d_comp = max(1.0, min(5.0, 1.0 + 4.0 * min(1.0, ratio / 1.15)))
    else:
        d_comp = 3.6
    if vacancy.salary and vacancy.salary.from_amount and vacancy.salary.to_amount and vacancy.salary.to_amount > vacancy.salary.from_amount * WIDE_FORK_RATIO:
        d_comp = max(1.0, d_comp - 0.6)

    # Формат и локация (`RELOCATION_CITY_CREDIT = 0.70`)
    wf = vacancy.work_format.strip().lower()
    same_city = vacancy.area.strip().casefold() == profile.city.strip().casefold()
    if wf == "remote":
        d_loc = 5.0
    elif same_city:
        d_loc = 5.0 if wf in {"hybrid", "office"} else 4.2
    elif relocation_ready:
        d_loc = 1.0 + 4.0 * RELOCATION_CITY_CREDIT
    else:
        d_loc = 1.5

    # Риски / безопасность
    rf = VacancyRedFlagDetector().analyze(vacancy)
    d_safe = max(1.0, 5.0 - 4.0 * rf.risk_score)

    # Цифровой двойник 8 читателей hh.ru
    twin = HH8ReaderDigitalTwin(policy or ApplicationPolicy()).evaluate(vacancy, profile, now=ref)
    d_twin = 1.0 + 4.0 * twin.combined_survival_prob

    # Окупаемость усилий (штраф за тяжёлое тестовое, внешний портал и устаревшую публикацию)
    d_ev = 5.0
    if vacancy.has_test:
        d_ev -= 1.0
    if vacancy.response_url:
        d_ev -= 0.7
    pub = _aware(vacancy.published_at)
    if pub is not None and (ref - pub).days > 30:
        d_ev -= 1.5
    d_ev = max(1.0, d_ev)

    dims = {
        "directed_skills": round(d_skills, 3),
        "compensation": round(d_comp, 3),
        "format_location": round(d_loc, 3),
        "safety_health": round(d_safe, 3),
        "hh_8_readers": round(d_twin, 3),
        "effort_ev": round(d_ev, 3),
    }
    factors = tuple(
        (key, _DIM_LABELS[key], round(_DIM_WEIGHTS[key] * dims[key], 4))
        for key in _DIM_WEIGHTS
    )
    overall = round(sum(val for _, _, val in factors), 3)
    hourly = round(net_mid / 168.0) if net_mid is not None else None
    return MultiDimScorecard(
        vacancy_id=vacancy.vacancy_id,
        title=vacancy.title,
        employer_name=vacancy.employer_name,
        overall_5=overall,
        grade=_letter_grade(overall),
        net_monthly_rub=net_mid,
        effective_hourly_rub=hourly,
        dimensions=dims,
        factors=factors,
        red_flag_level=rf.risk_level,
        red_flag_codes=tuple(f.code for f in rf.findings),
        directed_missing_skills=cov.missing,
        directed_implied_skills=cov.matched_implied,
    )


def compare_offers(
    vacancies: Sequence[Vacancy],
    profile: CandidateProfile,
    *,
    perks_by_id: Mapping[str, Sequence[str]] | None = None,
    relocation_ready: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Сравнивает вакансии/офферы по 6-мерной шкале A–F и объясняет `neighbor_edge`."""
    q = compute_salary_quartiles(vacancies)
    median_rub = q.get("median_net_rub") if q.get("shown") else None
    cards = [
        score_vacancy_multidim(
            v,
            profile,
            relocation_ready=relocation_ready,
            market_median_rub=median_rub,
            now=now,
        )
        for v in vacancies
    ]
    cards.sort(key=lambda c: (-c.overall_5, -(c.net_monthly_rub or 0), c.vacancy_id))

    rows: list[dict[str, Any]] = []
    for idx, card in enumerate(cards):
        edge = None
        if idx + 1 < len(cards):
            edge = explain_neighbor_edge(card.factors, cards[idx + 1].factors)
        raw_perks = list((perks_by_id or {}).get(card.vacancy_id, ()))
        clean_perks = [OFFER_PERKS[p] for p in raw_perks if p in OFFER_PERKS]
        rows.append(
            {
                "rank": idx + 1,
                "vacancy_id": card.vacancy_id,
                "title": card.title,
                "employer_name": card.employer_name,
                "grade": card.grade,
                "overall_5": card.overall_5,
                "net_monthly_rub": card.net_monthly_rub,
                "effective_hourly_rub": card.effective_hourly_rub,
                "dimensions": card.dimensions,
                "red_flag_level": card.red_flag_level,
                "red_flag_codes": list(card.red_flag_codes),
                "directed_missing_skills": list(card.directed_missing_skills),
                "directed_implied_skills": {
                    k: {"covered_by": v[0], "credit": v[1]}
                    for k, v in card.directed_implied_skills.items()
                },
                "perks": clean_perks,
                "neighbor_edge": edge,
            }
        )
    return {
        "count": len(rows),
        "salary_quartiles": q,
        "ranked": rows,
    }
