"""Проверка бюджета прогрессивного раскрытия Agent Skills (SKILL.md + references/).

Проверяет без сторонних зависимостей:
1. Валидный YAML frontmatter (`name`, `description`) и консервативная оценка токенов метаданных <= 100.
2. Длина тела `SKILL.md` <= 500 строк (уровень 2 прогрессивного раскрытия).
3. Все относительные ссылки в `SKILL.md` разрешаются внутри каталога навыка без symlinks и `..`.
4. Отсутствие встроенных секретов и токенов (`Bearer `, `HH_AGENT_MCP_TOKEN=`, приватных ключей).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SKILL_GLOB = "examples/skills/*/SKILL.md"
MAX_METADATA_TOKENS = 100
MAX_BODY_LINES = 500
MAX_REFERENCE_LINES = 500

_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
_WORD_RE = re.compile(r"\S+")
_SECRET_RE = re.compile(
    r"(?:bearer\s+[a-z0-9._\-]{8,}|hh_agent_mcp_token\s*=\s*\S+|-----begin\s+(?:rsa|ec|openssh|private)\s+key-----)",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Консервативная детерминированная оценка числа токенов (без tiktoken)."""
    clean = text.strip()
    if not clean:
        return 0
    by_words = math.ceil(len(_WORD_RE.findall(clean)) * 1.35)
    by_chars = math.ceil(len(clean) / 3.5)
    return max(by_words, by_chars)


def _split_frontmatter(raw: str) -> tuple[str, str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("Отсутствует открывающий YAML frontmatter '---'")
    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("Отсутствует закрывающий разделитель YAML frontmatter '---'")
    return "\n".join(lines[1:end_idx]), "\n".join(lines[end_idx + 1 :])


def check_skill_file(
    skill_path: Path,
    *,
    max_metadata_tokens: int = MAX_METADATA_TOKENS,
    max_body_lines: int = MAX_BODY_LINES,
) -> dict[str, Any]:
    """Проверяет один `SKILL.md` и его `references/` на бюджет токенов и безопасность."""
    errors: list[str] = []
    skill_dir = skill_path.parent.resolve()
    raw = skill_path.read_text(encoding="utf-8")

    try:
        frontmatter, body = _split_frontmatter(raw)
    except ValueError as exc:
        return {
            "skill": skill_path.relative_to(ROOT).as_posix() if skill_path.is_relative_to(ROOT) else skill_path.name,
            "ok": False,
            "errors": [str(exc)],
        }

    meta_tokens = estimate_tokens(frontmatter)
    body_lines = len(body.strip().splitlines()) if body.strip() else 0
    has_name = bool(re.search(r"^name:\s*\S+", frontmatter, re.MULTILINE))
    has_desc = bool(re.search(r"^description:\s*\S+", frontmatter, re.MULTILINE))
    if not has_name:
        errors.append("Отсутствует обязательное поле frontmatter: name")
    if not has_desc:
        errors.append("Отсутствует обязательное поле frontmatter: description")
    if meta_tokens > max_metadata_tokens:
        errors.append(f"Превышен бюджет метаданных: {meta_tokens} > {max_metadata_tokens} токенов")
    if body_lines > max_body_lines:
        errors.append(f"Превышена длина тела SKILL.md: {body_lines} > {max_body_lines} строк")
    if _SECRET_RE.search(raw):
        errors.append("Обнаружен потенциальный секрет или токен в SKILL.md")

    refs_checked: list[dict[str, Any]] = []
    for match in _LINK_RE.finditer(body):
        href = match.group(1).strip().split()[0].strip("<>")
        if href.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target_rel = href.split("#", 1)[0]
        if not target_rel:
            continue
        candidate = skill_dir / target_rel
        if candidate.is_symlink() or candidate.is_junction():
            errors.append(f"Ссылка на symlink запрещена: {href}")
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(skill_dir):
            errors.append(f"Ссылка выходит за пределы каталога навыка: {href}")
            continue
        if not resolved.is_file():
            errors.append(f"Битая ссылка в навыке: {href}")
            continue
        ref_text = resolved.read_text(encoding="utf-8")
        ref_lines = len(ref_text.splitlines())
        if ref_lines > MAX_REFERENCE_LINES:
            errors.append(f"Справочный файл {target_rel} превышает {MAX_REFERENCE_LINES} строк ({ref_lines})")
        if _SECRET_RE.search(ref_text):
            errors.append(f"Обнаружен потенциальный секрет в {target_rel}")
        refs_checked.append({"path": target_rel, "lines": ref_lines, "est_tokens": estimate_tokens(ref_text)})

    rel_label = skill_path.resolve().relative_to(ROOT).as_posix() if skill_path.resolve().is_relative_to(ROOT) else skill_path.name
    return {
        "skill": rel_label,
        "ok": not errors,
        "metadata_tokens": meta_tokens,
        "max_metadata_tokens": max_metadata_tokens,
        "body_lines": body_lines,
        "max_body_lines": max_body_lines,
        "references": refs_checked,
        "errors": errors,
    }


def check_all_skills(root: Path = ROOT) -> dict[str, Any]:
    files = sorted(root.glob(DEFAULT_SKILL_GLOB))
    if not files:
        return {"ok": False, "skills": [], "errors": ["Не найдено ни одного SKILL.md в examples/skills/"]}
    results = [check_skill_file(p) for p in files]
    return {
        "ok": all(r["ok"] for r in results),
        "skills": results,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path, help="Необязательные пути к SKILL.md")
    args = parser.parse_args(argv)
    if args.paths:
        results = [check_skill_file(p) for p in args.paths]
        payload = {"ok": all(r["ok"] for r in results), "skills": results}
    else:
        payload = check_all_skills(ROOT)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
