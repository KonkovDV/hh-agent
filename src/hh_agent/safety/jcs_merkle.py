"""RFC 8785 JCS канонизация JSON и бинарное дерево Меркла (RFC 6962 / RFC 9162).

Перенесено из KonkovDV/Mandat (`audit/jcs.py` и `audit/merkle.py`) на чистом stdlib.
Хэши листьев и узлов разделены префиксами 0x00 и 0x01 для защиты от second-preimage атак.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from decimal import Context, Decimal
from json.encoder import encode_basestring as _json_encode_str
from typing import Any

MAX_SAFE_INT = 2**53 - 1  # IEEE 754 Number.MAX_SAFE_INTEGER (RFC 7493 §2.2)

_EXACT = Context(prec=40)


class JcsError(ValueError):
    """Значение нельзя канонизировать по RFC 8785."""


def _utf16_key(text: str) -> bytes:
    return text.encode("utf-16-be", "surrogatepass")


def _encode_jcs_string(text: str) -> str:
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise JcsError("одиночный суррогат в строке недопустим по RFC 8785") from exc
    return _json_encode_str(text)


def _encode_jcs_number(value: float) -> str:
    if math.isnan(value) or math.isinf(value):
        raise JcsError("NaN и бесконечность в JSON недопустимы по RFC 8785")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    digits_tuple, exponent = Decimal(repr(abs(value))).normalize(_EXACT).as_tuple()[1:]
    digits = "".join(str(d) for d in digits_tuple)
    k = len(digits)
    n = int(exponent) + k
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        exp_val = n - 1
        body = (
            digits[0]
            + ("." + digits[1:] if k > 1 else "")
            + "e"
            + ("+" if exp_val >= 0 else "-")
            + str(abs(exp_val))
        )
    return sign + body


def canonicalize_jcs(value: Any) -> str:
    """Сериализует JSON-совместимое значение в каноническую строку RFC 8785 (JCS)."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INT:
            raise JcsError(f"целое {value} выходит за пределы ±(2**53 - 1)")
        return str(value)
    if isinstance(value, float):
        return _encode_jcs_number(value)
    if isinstance(value, str):
        return _encode_jcs_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize_jcs(v) for v in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise JcsError("ключ объекта JSON должен быть строкой")
        keys = sorted(value) if all(k.isascii() for k in value) else sorted(value, key=_utf16_key)
        return "{" + ",".join(_encode_jcs_string(k) + ":" + canonicalize_jcs(value[k]) for k in keys) + "}"
    raise JcsError(f"тип {type(value).__name__} не поддерживается в JCS")


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split_pow2(n: int) -> int:
    k = 1
    while (k << 1) < n:
        k <<= 1
    return k


def merkle_root(leaves: Sequence[bytes]) -> bytes:
    """Корень MTH из RFC 6962 по хэшам листьев."""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").digest()
    if n == 1:
        return leaves[0]
    k = _split_pow2(n)
    return node_hash(_merkle_root_range(leaves, 0, k), _merkle_root_range(leaves, k, n))


def _merkle_root_range(leaves: Sequence[bytes], start: int, end: int) -> bytes:
    n = end - start
    if n == 0:
        return hashlib.sha256(b"").digest()
    if n == 1:
        return leaves[start]
    k = _split_pow2(n)
    return node_hash(_merkle_root_range(leaves, start, start + k), _merkle_root_range(leaves, start + k, end))


def _inclusion_proof_range(index: int, leaves: Sequence[bytes], start: int, end: int) -> list[bytes]:
    n = end - start
    if n == 1:
        return []
    k = _split_pow2(n)
    if index < k:
        proof = _inclusion_proof_range(index, leaves, start, start + k)
        proof.append(_merkle_root_range(leaves, start + k, end))
        return proof
    proof = _inclusion_proof_range(index - k, leaves, start + k, end)
    proof.append(_merkle_root_range(leaves, start, start + k))
    return proof


def inclusion_proof(index: int, leaves: Sequence[bytes]) -> list[bytes]:
    """Доказательство включения PATH(m, D[n]) по RFC 6962 §2.1.1."""
    n = len(leaves)
    if not 0 <= index < n:
        raise IndexError(f"индекс листа {index} вне диапазона [0, {n})")
    if n == 1:
        return []
    k = _split_pow2(n)
    if index < k:
        return [*_inclusion_proof_range(index, leaves, 0, k), _merkle_root_range(leaves, k, n)]
    return [*_inclusion_proof_range(index - k, leaves, k, n), _merkle_root_range(leaves, 0, k)]


def verify_inclusion(
    leaf: bytes,
    index: int,
    size: int,
    proof: Sequence[bytes],
    expected_root: bytes,
) -> bool:
    """Верификация доказательства включения по RFC 9162 §2.1.3.2."""
    if not 0 <= index < size:
        return False
    fn = index
    sn = size - 1
    current = leaf
    for sibling in proof:
        if sn == 0:
            return False
        if (fn & 1) or fn == sn:
            current = node_hash(sibling, current)
            if not (fn & 1):
                while (fn & 1) == 0 and fn != 0:
                    fn >>= 1
                    sn >>= 1
        else:
            current = node_hash(current, sibling)
        fn >>= 1
        sn >>= 1
    return sn == 0 and current == expected_root


def build_journal_merkle(records: Sequence[dict[str, Any]]) -> tuple[str, list[bytes]]:
    """Строит бинарное дерево Меркла над JCS-канонизированными записями журнала."""
    leaves = [leaf_hash(canonicalize_jcs(rec).encode("utf-8")) for rec in records]
    return merkle_root(leaves).hex(), leaves
