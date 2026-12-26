"""Проверка контрольной суммы ИНН РФ по алгоритму ФНС (без сетевых вызовов).

Перенесено из `KonkovDV/fsp-talent` (`backend/app/services/inn.py`).
"""

from __future__ import annotations


def _digit(inn: str, coeffs: list[int]) -> str:
    return str(sum(int(n) * c for n, c in zip(inn, coeffs, strict=True)) % 11 % 10)


def inn_is_valid(inn: str) -> bool:
    clean = inn.strip()
    if not clean.isdigit():
        return False
    if len(clean) == 10:
        return clean[9] == _digit(clean[:9], [2, 4, 10, 3, 5, 9, 4, 6, 8])
    if len(clean) == 12:
        n11 = _digit(clean[:10], [7, 2, 4, 10, 3, 5, 9, 4, 6, 8])
        n12 = _digit(clean[:11], [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8])
        return clean[10] == n11 and clean[11] == n12
    return False


def published_inn(inn: str | None) -> bool:
    return inn is not None and inn_is_valid(inn)
