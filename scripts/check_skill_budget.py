"""Проверка бюджета прогрессивного раскрытия Agent Skills (SKILL.md + references/).

Проверяет без сторонних зависимостей:
1. Валидный YAML frontmatter (`name`, `description`) и консервативная оценка токенов метаданных <= 100.
2. Длина тела `SKILL.md` <= 500 строк (уровень 2 прогрессивного раскрытия).
3. Все относительные ссылки в `SKILL.md` разрешаются внутри каталога навыка без symlinks и `..`.
4. Отсутствие встроенных секретов и токенов (`Bearer `, `HH_AGENT_MCP_TOKEN=`, приватных ключей).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from hh_agent.safety.prompt_guard import detect_prompt_injection  # noqa: E402

DEFAULT_SKILL_GLOB = "examples/skills/*/SKILL.md"
MAX_METADATA_TOKENS = 100
MAX_BODY_LINES = 500
MAX_REFERENCE_LINES = 500

_FENCED_RE = re.compile(r"```.*?```", re.DOTALL)
_LINK_RE = re.compile(r"!?\[[^\[\]\n]*\]\(([^)\n]+)\)")
_WORD_RE = re.compile(r"\S+")
_SECRET_RE = re.compile(
    r"(?:bearer\s+[a-z0-9._\-]{8,}|hh_agent_mcp_token\s*=\s*\S+|-----begin\s+(?:rsa|ec|openssh|private)\s+key-----|"
    r"ghp_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|sk-[a-z0-9_-]{20,}|xox[baprs]-[a-z0-9_-]{10,}|glpat-[a-z0-9_-]{10,}|AIza[0-9A-Za-z_\-]{20,})",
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


def _linked(path: Path, stop_at: Path = ROOT) -> bool:
    resolved_stop = stop_at.resolve()
    if not path.is_relative_to(stop_at) and not path.is_relative_to(resolved_stop):
        return path.is_symlink() or path.is_junction()
    for entry in (path, *path.parents):
        if entry.is_symlink() or entry.is_junction():
            return True
        if entry in {stop_at, resolved_stop}:
            break
    return False


def _inspect(label: str, text: str, errors: list[str]) -> str:
    if _SECRET_RE.search(text):
        errors.append(f"Обнаружен потенциальный секрет в {label}")
    if re.search(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", text):
        errors.append(f"Скрытые символы в {label}")
    if detect_prompt_injection(text):
        errors.append(f"Prompt injection в {label}")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_skill_file(
    skill_path: Path,
    *,
    max_metadata_tokens: int = MAX_METADATA_TOKENS,
    max_body_lines: int = MAX_BODY_LINES,
) -> dict[str, Any]:
    """Проверяет один `SKILL.md` и его `references/` на бюджет токенов и безопасность."""
    errors: list[str] = []
    if _linked(skill_path.absolute()):
        return {"skill": skill_path.name, "ok": False, "errors": ["SKILL.md не может быть символической ссылкой"]}
    skill_dir = skill_path.parent.resolve()
    raw = skill_path.read_bytes().decode("utf-8")

    try:
        frontmatter, body = _split_frontmatter(raw)
    except ValueError as exc:
        return {
            "skill": skill_path.resolve().relative_to(ROOT).as_posix() if skill_path.resolve().is_relative_to(ROOT) else skill_path.name,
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
    digest = _inspect("SKILL.md", raw, errors)
    references: set[Path] = set()
    ref_dir = skill_dir / "references"
    if _linked(ref_dir):
        errors.append("references symlink запрещён")
    elif ref_dir.is_dir():
        for base, directories, files in ref_dir.walk():
            for name in directories.copy():
                if _linked(base / name):
                    directories.remove(name)
                    errors.append("references symlink запрещён")
            references.update(base / name for name in files)

    refs_checked: list[dict[str, Any]] = []
    body_for_links = _FENCED_RE.sub("", body)
    for match in _LINK_RE.finditer(body_for_links):
        href = (match.group(1).split() or [""])[0].strip("<>")
        if href.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target_rel = href.split("#", 1)[0]
        if not target_rel:
            continue
        candidate = skill_dir / target_rel
        if ".." in Path(target_rel).parts or Path(target_rel).anchor or _linked(candidate):
            errors.append(f"Ссылка на symlink запрещена: {href}")
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(skill_dir):
            errors.append(f"Ссылка выходит за пределы каталога навыка: {href}")
            continue
        if not resolved.is_file():
            errors.append(f"Битая ссылка в навыке: {href}")
            continue
        references.add(resolved)
    for resolved in sorted(references):
        target_rel = resolved.relative_to(skill_dir).as_posix()
        if _linked(resolved) or not resolved.is_file():
            errors.append(f"Недопустимый файл references: {target_rel}")
            continue
        ref_text = resolved.read_bytes().decode("utf-8")
        ref_lines = len(ref_text.splitlines())
        if ref_lines > MAX_REFERENCE_LINES:
            errors.append(f"Справочный файл {target_rel} превышает {MAX_REFERENCE_LINES} строк ({ref_lines})")
        ref_digest = _inspect(target_rel, ref_text, errors)
        refs_checked.append({"path": target_rel, "sha256": ref_digest, "lines": ref_lines, "est_tokens": estimate_tokens(ref_text)})

    rel_label = skill_path.resolve().relative_to(ROOT).as_posix() if skill_path.resolve().is_relative_to(ROOT) else skill_path.name
    return {
        "skill": rel_label, "sha256": digest,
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


def build_context_audit(root: Path = ROOT) -> dict[str, Any]:
    """Считает бюджет токенов основных источников контекста (AGENTS.md, SKILL.md, MCP, repo_map)."""
    agents_md = root / "AGENTS.md"
    agents_text = agents_md.read_text(encoding="utf-8") if agents_md.is_file() else ""
    skills = check_all_skills(root)
    src_root = root / "src"
    if str(src_root) not in sys.path:
        sys.path.insert(0, str(src_root))
    from hh_agent.interfaces.mcp_server import MCPToolRegistry

    full_json = json.dumps(MCPToolRegistry(tool_profile="full").list_tools(), ensure_ascii=False, separators=(",", ":"))
    core_json = json.dumps(MCPToolRegistry(tool_profile="core").list_tools(), ensure_ascii=False, separators=(",", ":"))
    full_b = len(full_json.encode("utf-8"))
    core_b = len(core_json.encode("utf-8"))
    mcp_savings = round((1.0 - (core_b / full_b)) * 100.0, 1) if full_b else 0.0

    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from gen_repo_map import build_repo_map

    repo_map_text = build_repo_map(root)
    large_files: list[dict[str, Any]] = []
    for py_file in sorted((root / "src" / "hh_agent").rglob("*.py")):
        line_cnt = len(py_file.read_text(encoding="utf-8").splitlines())
        if line_cnt > 1200:
            large_files.append({"path": py_file.relative_to(root).as_posix(), "lines": line_cnt})
    large_files.sort(key=lambda item: -item["lines"])

    return {
        "agents_md_lines": len(agents_text.splitlines()),
        "agents_md_bytes": len(agents_text.encode("utf-8")),
        "agents_md_est_tokens": estimate_tokens(agents_text),
        "skills_ok": skills["ok"],
        "skills_count": len(skills["skills"]),
        "skill_metadata_tokens": [s["metadata_tokens"] for s in skills["skills"]],
        "mcp_full_tools": 28,
        "mcp_full_bytes": full_b,
        "mcp_full_est_tokens": (full_b + 3) // 4,
        "mcp_core_tools": 8,
        "mcp_core_bytes": core_b,
        "mcp_core_est_tokens": (core_b + 3) // 4,
        "mcp_core_savings_pct": mcp_savings,
        "repo_map_bytes": len(repo_map_text.encode("utf-8")),
        "repo_map_est_tokens": estimate_tokens(repo_map_text),
        "large_src_files_over_1200_lines": large_files,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path, help="Необязательные пути к SKILL.md")
    parser.add_argument("--context-audit", action="store_true", help="Вывести JSON-аудит бюджета контекста")
    args = parser.parse_args(argv)
    if args.context_audit:
        print(json.dumps(build_context_audit(ROOT), ensure_ascii=False, indent=2))
        return 0
    if args.paths:
        results = [check_skill_file(p) for p in args.paths]
        payload = {"ok": all(r["ok"] for r in results), "skills": results}
    else:
        payload = check_all_skills(ROOT)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
