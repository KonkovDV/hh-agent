"""Прогрессивный НДФЛ (НК РФ ст. 224, редакция с 2025 года) для расчёта net/gross.

Перенесено из `KonkovDV/fsp-talent` (`backend/app/services/salary_net.py`):
13% до 2.4 млн, 15% до 5 млн, 18% до 20 млн, 20% до 50 млн, 22% свыше 50 млн руб./год.
Округление ежемесячной суммы на руки — до 100 рублей.
"""

from __future__ import annotations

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


def net_monthly(gross_monthly: int) -> int:
    if gross_monthly <= 0:
        return 0
    annual = gross_monthly * 12
    monthly = (annual - annual_tax(annual)) / 12
    return int(round(monthly / 100) * 100)


def gross_for_net(net: int) -> int:
    if net <= 0:
        return 0
    lo, hi = net, max(net, 1)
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
