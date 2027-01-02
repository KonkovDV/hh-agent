"""Прогрессивный НДФЛ (НК РФ ст. 224, редакция с 2025 года) для расчёта net/gross.

Перенесено из `KonkovDV/fsp-talent` (`backend/app/services/salary_net.py`):
13% до 2.4 млн, 15% до 5 млн, 18% до 20 млн, 20% до 50 млн, 22% свыше 50 млн руб./год.
Для показа округляем до 100 рублей. Для сравнения с порогом берём полные рубли.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from fractions import Fraction
from typing import Any, Final

MROT_2026_GROSS_RUB: Final[int] = 27_093
MROT_2027_GROSS_RUB: Final[int] = 28_935
MROT_2027_EFFECTIVE_DATE: Final[date] = date(2027, 1, 1)

_MROT_SCHEDULE: Final[tuple[tuple[date, int, int], ...]] = (
    (MROT_2027_EFFECTIVE_DATE, MROT_2027_GROSS_RUB, 2027),
    (date(2026, 1, 1), MROT_2026_GROSS_RUB, 2026),
)


def mrot_info_for_date(as_of: date | datetime | None = None) -> tuple[int, int]:
    """Возвращает `(mrot_gross_rub, year)` по дате действия (2026: 27 093 ₽, с 2027-01-01: 28 935 ₽)."""
    if as_of is None:
        ref = datetime.now(UTC).date()
    elif isinstance(as_of, datetime):
        ref = as_of.date()
    else:
        ref = as_of
    for eff_date, amount, year in _MROT_SCHEDULE:
        if ref >= eff_date:
            return amount, year
    return MROT_2026_GROSS_RUB, 2026


def mrot_for_date(as_of: date | datetime | None = None) -> int:
    """Возвращает действующий федеральный МРОТ (gross RUB) на дату `as_of`."""
    return mrot_info_for_date(as_of)[0]

DEFAULT_FX_TO_RUB: dict[str, float] = {
    "RUR": 1.0,
    "RUB": 1.0,
    "USD": 95.0,
    "EUR": 102.0,
    "KZT": 0.19,
    "BYN": 29.0,
    "UZS": 0.0075,
    "GEL": 35.0,
}

_BANDS: tuple[tuple[int | None, int], ...] = (
    (2_400_000, 13),
    (5_000_000, 15),
    (20_000_000, 18),
    (50_000_000, 20),
    (None, 22),
)
_CAP = 100_000_000


def annual_tax(income: int) -> int:
    tax = 0
    prev = 0
    for edge, rate in _BANDS:
        if income <= prev:
            break
        top = income if edge is None else min(income, edge)
        tax += (top - prev) * rate // 100
        if edge is None or income <= edge:
            break
        prev = edge
    return tax


def _annual_net(gross_monthly: int) -> int:
    annual = gross_monthly * 12
    return annual - annual_tax(annual)


def whole_net_rub(amount: int | None, currency: str, *, gross: bool) -> int | None:
    """Полные рубли за месяц по модели проекта. Для валюты это оценка по фиксированному курсу."""
    if type(amount) is not int or amount <= 0 or type(gross) is not bool or not isinstance(currency, str):
        return None
    code = currency.strip().upper()
    if code not in {"RUB", "RUR"}:
        rate = DEFAULT_FX_TO_RUB.get(code)
        if rate is None:
            return None
        amount = int(amount * Fraction(str(rate)))
    return _annual_net(amount) // 12 if gross else amount


def net_monthly(gross_monthly: int) -> int:
    if gross_monthly <= 0:
        return 0
    monthly = _annual_net(gross_monthly) / 12
    return int(round(monthly / 100) * 100)


def _estimate_gross_monthly(net: int) -> int:
    rem_net = float(net) * 12.0
    gross_annual = 0.0
    prev_cap = 0.0
    for edge, rate in _BANDS:
        keep = (100 - rate) / 100.0
        if edge is None:
            gross_annual += rem_net / keep
            break
        band_gross = float(edge) - prev_cap
        band_net = band_gross * keep
        if rem_net <= band_net:
            gross_annual += rem_net / keep
            break
        gross_annual += band_gross
        rem_net -= band_net
        prev_cap = float(edge)
    return max(1, int(gross_annual // 12))


def gross_for_net(net: int) -> int:
    if net <= 0:
        return 0
    est = min(_CAP, _estimate_gross_monthly(net))
    lo = max(net, est - 300)
    hi = min(_CAP, max(lo, est + 300))
    while net_monthly(lo) >= net and lo > net:
        lo = max(net, lo - 300)
    while net_monthly(hi) < net and hi < _CAP:
        hi = min(hi * 2, _CAP)
    best = hi
    while lo <= hi:
        mid = (lo + hi) // 2
        if net_monthly(mid) < net:
            lo = mid + 1
        else:
            best, hi = mid, mid - 1
    return best


def as_gross(amount: int, basis: str) -> int:
    return gross_for_net(amount) if basis == "net" else amount


def normalize_salary_to_rub(
    from_amount: int | None,
    to_amount: int | None,
    currency: str = "RUR",
    gross: bool = True,
    *,
    rates: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Оффлайн-пересчёт вилки СНГ/валюты (`KZT`, `BYN`, `USD`, `EUR`) в рубли gross/net (НК РФ ст. 224)."""
    cur = (currency or "RUR").strip().upper()
    fx_table = dict(DEFAULT_FX_TO_RUB)
    if rates:
        for k, v in rates.items():
            if v > 0:
                fx_table[k.strip().upper()] = float(v)
    rate = fx_table.get(cur)
    if rate is None:
        return {
            "supported_currency": False,
            "currency": cur,
            "fx_rate_to_rub": None,
            "is_fx_estimate": False,
            "rub_gross_from": None,
            "rub_gross_to": None,
            "rub_net_from": None,
            "rub_net_to": None,
            "ceiling_only": from_amount is None and to_amount is not None,
        }

    def conv(val: int | None) -> tuple[int | None, int | None]:
        if val is None or val <= 0:
            return None, None
        rub_val = int(round(val * rate))
        if gross:
            return rub_val, net_monthly(rub_val)
        return gross_for_net(rub_val), int(round(rub_val / 100) * 100)

    g_from, n_from = conv(from_amount)
    g_to, n_to = conv(to_amount)
    return {
        "supported_currency": True,
        "currency": cur,
        "fx_rate_to_rub": rate,
        "is_fx_estimate": cur not in {"RUR", "RUB"},
        "rub_gross_from": g_from,
        "rub_gross_to": g_to,
        "rub_net_from": n_from,
        "rub_net_to": n_to,
        "ceiling_only": from_amount is None and to_amount is not None,
    }
