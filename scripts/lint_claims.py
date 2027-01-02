"""Governance-линтер hh-agent (паттерн KonkovDV/Mandat + KonkovDV/OMEGA-MATH + KonkovDV/Provero).

Проверяет без сторонних зависимостей:
1. Отсутствие запрещённых формулировок из `BANNED_CLAIMS.txt` в `.md/.py/.toml/.txt`
   (а при передаче путей аргументами, например `_site`, также `.html/.json/.js/.css`).
2. Четырёхсторонняя синхронность версии: `pyproject.toml == src/hh_agent/__init__.py == mcp_server.py == CITATION.cff`.
3. Отсутствие пропущенных тестов (`@pytest.mark.skip`, `pytest.skip(`) в `tests/`.
4. Актуальность диапазона `C-01`–`C-NN` в шапке `CLAIMS_REGISTRY.md` и непрерывность нумерации строк.
5. Отсутствие устаревших чисел MCP-инструментов (например `21`) в `README.md`, `README.en.md`, `docs/adr/ADR-004*` и `_LIMITS_FALLBACK_MD`.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_FILES = {"CLAIMS_REGISTRY.md", "BANNED_CLAIMS.txt", "lint_claims.py"}
SKIP_DIRS = {".git", ".pytest_cache", "__pycache__", "outputs", ".venv", "venv", "build", "dist", "_site", ".cache", ".mcp-trash"}
SUFFIXES = {".md", ".py", ".toml", ".txt"}
TARGET_SUFFIXES = {".md", ".py", ".toml", ".txt", ".html", ".json", ".js", ".css", ".xml", ".svg"}


def _load_banned_phrases() -> list[str]:
    banned_path = ROOT / "BANNED_CLAIMS.txt"
    return [
        line.strip()
        for line in banned_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]


def _iter_repo_files(subdirs: tuple[str, ...]) -> list[Path]:
    files: list[Path] = []
    for child in sorted(ROOT.iterdir()):
        if child.is_file() and child.suffix in SUFFIXES and child.name not in SKIP_FILES:
            files.append(child)
    for name in subdirs:
        base = ROOT / name
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in TARGET_SUFFIXES or path.name in SKIP_FILES:
                continue
            if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.relative_to(ROOT).parts):
                continue
            files.append(path)
    return files


def check_banned_claims(targets: list[Path] | None = None) -> tuple[int, list[str]]:
    phrases = _load_banned_phrases()
    hits: list[str] = []
    if targets:
        files: list[Path] = []
        for target in targets:
            resolved = target.resolve()
            if resolved.is_file() and resolved.suffix in TARGET_SUFFIXES:
                files.append(resolved)
            elif resolved.is_dir():
                for path in sorted(resolved.rglob("*")):
                    if path.is_file() and path.suffix in TARGET_SUFFIXES and path.name not in SKIP_FILES:
                        files.append(path)
        for path in files:
            text = path.read_text(encoding="utf-8", errors="ignore").casefold()
            for phrase in phrases:
                if phrase.casefold() in text:
                    hits.append(f"{path.as_posix()}: найдена запрещённая формулировка «{phrase}»")
        return len(phrases), hits

    for path in _iter_repo_files(("docs", "src", "site", "scripts", "examples", "datasheets", "model_cards")):
        text = path.read_text(encoding="utf-8", errors="ignore").casefold()
        rel = path.relative_to(ROOT).as_posix()
        for phrase in phrases:
            if phrase.casefold() in text:
                hits.append(f"{rel}: найдена запрещённая формулировка «{phrase}»")
    return len(phrases), hits


def check_version_sync() -> list[str]:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    init_py = (ROOT / "src" / "hh_agent" / "__init__.py").read_text(encoding="utf-8")
    mcp = (ROOT / "src" / "hh_agent" / "interfaces" / "mcp_server.py").read_text(encoding="utf-8")
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    m_init = re.search(r'^__version__\s*=\s*"([^"]+)"', init_py, re.MULTILINE)
    m_mcp = re.search(r'"serverInfo":\s*\{"name":\s*"hh-agent",\s*"version":\s*"([^"]+)"\}', mcp)
    m_cit = re.search(r'^version:\s*"([^"]+)"', citation, re.MULTILINE)
    if not m_py or not m_init or not m_mcp or not m_cit:
        return ["Не удалось извлечь версию из pyproject.toml, __init__.py, mcp_server.py или CITATION.cff"]
    versions = {
        "pyproject.toml": m_py.group(1),
        "src/hh_agent/__init__.py": m_init.group(1),
        "mcp_server.py": m_mcp.group(1),
        "CITATION.cff": m_cit.group(1),
    }
    if len(set(versions.values())) != 1:
        return [f"Рассинхрон версий: {versions}"]
    return []


def check_no_skipped_tests() -> list[str]:
    hits: list[str] = []
    skip_rx = re.compile(r"@pytest\.mark\.skip|\bpytest\.skip\(")
    tests_dir = ROOT / "tests"
    if not tests_dir.exists():
        return hits
    for path in sorted(tests_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if skip_rx.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{line_no}: найден skip в тесте")
    return hits


def check_claims_registry_range() -> list[str]:
    registry_path = ROOT / "CLAIMS_REGISTRY.md"
    if not registry_path.is_file():
        return ["CLAIMS_REGISTRY.md не найден"]
    text = registry_path.read_text(encoding="utf-8")
    nums = [int(m.group(1)) for m in re.finditer(r"^\|\s*\*\*C-(\d+)\*\*\s*\|", text, re.MULTILINE)]
    if not nums:
        return ["CLAIMS_REGISTRY.md: не найдено ни одной строки | **C-NN** |"]
    expected = list(range(1, len(nums) + 1))
    if nums != expected:
        return [f"CLAIMS_REGISTRY.md: нарушена нумерация утверждений (ожидалось C-01..C-{len(nums):02d}, получено {nums[:5]}..{nums[-3:]})"]
    header_match = re.search(r"`C-01`[–-]`C-(\d+)`", text)
    if not header_match:
        return ["CLAIMS_REGISTRY.md: в шапке отсутствует диапазон `C-01`–`C-NN`"]
    declared_max = int(header_match.group(1))
    if declared_max != len(nums):
        return [
            f"CLAIMS_REGISTRY.md: рассинхрон диапазона в шапке (`C-01`–`C-{declared_max:02d}`) и фактического числа строк ({len(nums)})"
        ]
    return []


def check_mcp_tool_count_sync() -> list[str]:
    hits: list[str] = []
    stale_rx = re.compile(
        r"(?:\b(?:21|24)\s+(?:\S+\s+){0,2}(?:MCP|инструмент|tools?)\b|\bread_only_tools:\s*(?:21|24)\b)",
        re.IGNORECASE,
    )
    for rel in (
        "README.md",
        "README.en.md",
        "CITATION.cff",
        "AGENTS.md",
        "ARCHITECTURE.md",
        "docs/12_MCP_AGENT_INTEGRATION.md",
        "docs/adr/ADR-004-read-only-mcp-and-zero-pii-boundaries.md",
        "docs/13_LIVE_OPERATIONS_AND_COMPETITOR_SOTA_2026.md",
        "docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md",
        "docs/27_2027_REGULATORY_AND_MARKET_READINESS.md",
        "docs/GLOSSARY.md",
        "docs/roadmap.md",
        "site/copy.json",
        "site/index.html",
        "src/hh_agent/interfaces/mcp_server.py",
    ):
        path = ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if stale_rx.search(line):
                hits.append(f"{rel}:{line_no}: устаревшее число MCP-инструментов (ожидается 28)")
    return hits


def check_holdout_sha_sync() -> list[str]:
    """Проверяет криптографическую привязку holdout-набора: файл == sandbox_eval.py == prereg/datasheet."""
    holdout_path = ROOT / "data" / "fixtures" / "holdout_multidomain.json"
    if not holdout_path.is_file():
        return ["data/fixtures/holdout_multidomain.json не найден"]
    actual_sha = hashlib.sha256(holdout_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    errors: list[str] = []
    sandbox_py = (ROOT / "src" / "hh_agent" / "application" / "sandbox_eval.py").read_text(encoding="utf-8")
    m_code = re.search(r'^HOLDOUT_DATASET_SHA256(?:\s*:\s*[^=]+)?\s*=\s*"([0-9a-f]{64})"', sandbox_py, re.MULTILINE)
    if not m_code:
        errors.append("src/hh_agent/application/sandbox_eval.py: отсутствует закреплённая константа HOLDOUT_DATASET_SHA256")
    elif m_code.group(1) != actual_sha:
        errors.append(
            f"src/hh_agent/application/sandbox_eval.py: рассинхрон HOLDOUT_DATASET_SHA256 ({m_code.group(1)}) с файлом ({actual_sha})"
        )
    for rel in ("docs/preregistration.md", "datasheets/holdout.md"):
        doc_path = ROOT / rel
        if not doc_path.is_file():
            errors.append(f"{rel}: файл не найден для сверки SHA-256 holdout")
            continue
        if actual_sha not in doc_path.read_text(encoding="utf-8"):
            errors.append(f"{rel}: не найден актуальный LF SHA-256 файла holdout ({actual_sha})")
    return errors


def check_api_pivot_claims() -> list[str]:
    """Запрещает в активной документации обещания «публичного поиска api.hh.ru без токена» (пивот 2027-02-08)."""
    hits: list[str] = []
    stale_api_rx = re.compile(
        r"(?:публичн\w+\s+(?:поиск|доступ\s+к\s+вакансиям|api\.hh\.ru)|"
        r"поиск\s+вакансий\s+через\s+api\.hh\.ru\s+без\s+токена|"
        r"public\s+(?:vacancy\s+search\s+without\s+token|api\.hh\.ru))",
        re.IGNORECASE,
    )
    for rel in (
        "README.md",
        "README.en.md",
        "LIMITS.md",
        "docs/operations.md",
        "docs/12_MCP_AGENT_INTEGRATION.md",
        "docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md",
        "docs/27_2027_REGULATORY_AND_MARKET_READINESS.md",
        "docs/roadmap.md",
        "site/copy.json",
        "site/index.html",
        "site/try.html",
    ):
        path = ROOT / rel
        if not path.is_file():
            continue
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if stale_api_rx.search(line):
                hits.append(f"{rel}:{line_no}: устаревшее обещание публичного доступа к api.hh.ru (пивот 2027-02-08)")
    return hits


def check_evidence_tag_sync(evidence_path: Path, tag: str | None = None) -> list[str]:
    """Проверяет совпадение `evidence-summary.json` (`version`, `source_revision`) с git-тегом."""
    if not evidence_path.is_file():
        return [f"Файл evidence-summary.json не найден: {evidence_path}"]
    data = json.loads(evidence_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return [f"Некорректный формат evidence-summary.json: {evidence_path}"]
    resolved_tag = (tag or "").strip()
    if not resolved_tag:
        proc = subprocess.run(
            ["git", "tag", "--sort=-v:refname"],
            cwd=ROOT,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return ["Не удалось определить последний git-тег для сверки evidence-summary.json"]
        resolved_tag = proc.stdout.splitlines()[0].strip()
    if resolved_tag.startswith("-"):
        return [f"Недопустимое имя тега: {resolved_tag!r}"]
    expected_version = resolved_tag.removeprefix("v")
    rev_proc = subprocess.run(
        ["git", "rev-parse", f"{resolved_tag}^{{commit}}"],
        cwd=ROOT,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
        check=False,
    )
    if rev_proc.returncode != 0:
        return [f"Не удалось получить SHA коммита для тега {resolved_tag}"]
    expected_sha = rev_proc.stdout.strip()
    errors: list[str] = []
    if data.get("version") != expected_version:
        errors.append(
            f"evidence-summary.json: рассинхрон version ({data.get('version')!r}) и тега {resolved_tag!r}"
        )
    if data.get("source_revision") != expected_sha:
        errors.append(
            f"evidence-summary.json: рассинхрон source_revision ({data.get('source_revision')!r}) и SHA тега {resolved_tag} ({expected_sha})"
        )
    return errors



def check_claims_test_references() -> list[str]:
    """Каждая ссылка CLAIMS_REGISTRY.md на tests/scripts/src должна существовать (и функция в тесте)."""
    registry = ROOT / "CLAIMS_REGISTRY.md"
    if not registry.is_file():
        return ["CLAIMS_REGISTRY.md не найден"]
    errors: list[str] = []
    checked = 0
    for line_no, line in enumerate(registry.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.startswith("| **C-"):
            continue
        claim_id = line.split("|", 2)[1].strip().strip("*")
        for match in re.finditer(r"`((?:tests|scripts|src)/[^`\n]+?\.py)(?:::([A-Za-z_][A-Za-z0-9_]*))?`", line):
            rel_path, func_name = match.group(1), match.group(2)
            target = ROOT / rel_path
            checked += 1
            if not target.is_file():
                errors.append(f"CLAIMS_REGISTRY.md:{line_no} {claim_id}: отсутствует файл {rel_path}")
                continue
            if func_name and f"def {func_name}" not in target.read_text(encoding="utf-8"):
                errors.append(f"CLAIMS_REGISTRY.md:{line_no} {claim_id}: отсутствует тест {func_name} в {rel_path}")
    if checked == 0:
        return ["CLAIMS_REGISTRY.md: не найдено проверяемых ссылок на tests/scripts/src"]
    return errors

def check_mutation_counts() -> list[str]:
    """Сверяем текущие сводки. Исторические результаты в журнале относятся к своим тегам."""
    count = int(
        subprocess.check_output(
            [sys.executable, str(ROOT / "scripts/check_mutations.py"), "--count"],
            text=True, encoding="utf-8", errors="replace",
        )
    )
    errors: list[str] = []
    pattern = re.compile(
        r"(?:\b(?:(\d+)/)?(\d+)[`*]*\s+(?:isolated\s+|параллельных\s+|изолированных\s+)?(?:boundary mutations?\b|граничных\s+мутац|мутаций\b)|check_mutations\.py`?\s*\(?[`*]*(\d+)/(\d+))",
        re.I,
    )
    for name in (
        "CITATION.cff",
        "docs/05_AUDIT_REDTEAM_MURDER_BOARD.md",
        "README.md",
        "README.en.md",
        "SECURITY.md",
        "ARCHITECTURE.md",
        "AGENTS.md",
        "docs/27_2027_REGULATORY_AND_MARKET_READINESS.md",
    ):
        doc = ROOT / name
        content = doc.read_text(encoding="utf-8") if doc.is_file() else ""
        if name.startswith("docs/05_"):
            content = content.partition("## 5.")[2].partition("## 6.")[0]
        matches = list(pattern.finditer(content))
        if not matches and name != "CITATION.cff":
            errors.append(f"{name}: отсутствует актуальное число мутаций")
        for match in matches:
            if any(int(value) != count for value in match.groups() if value):
                errors.append(f"{name}: число мутаций расходится с check_mutations.py --count ({count})")
    return errors


def check_doc_version_headers() -> list[str]:
    """Проверяет согласованность версий в шапках docs/05_* и docs/evaluation.md с pyproject.toml."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    if not m_py:
        return ["Не удалось извлечь версию из pyproject.toml"]
    expected = m_py.group(1)
    errors: list[str] = []
    doc05 = ROOT / "docs" / "05_AUDIT_REDTEAM_MURDER_BOARD.md"
    if doc05.is_file():
        text05 = doc05.read_text(encoding="utf-8")
        m05 = re.search(r'^version:\s*"([^"]+)"', text05, re.MULTILINE)
        if not m05 or m05.group(1) != expected:
            errors.append(f"docs/05_AUDIT_REDTEAM_MURDER_BOARD.md: version в frontmatter расходится с {expected}")
        if "— `hh-agent v0.3.0`" in text05:
            errors.append("docs/05_AUDIT_REDTEAM_MURDER_BOARD.md: заголовок H1 всё ещё содержит устаревшее v0.3.0")
    history = ROOT / "docs/20_AGI_FIRST_PRINCIPLES_AND_SOTA_PLAN_2026_2028.md"
    if not re.search(r"^status: historical$", history.read_text(encoding="utf-8"), re.M):
        errors.append("docs/20: первоначальный план должен быть помечен historical")
    for rel in (
        "docs/25_PERSONAL_CAREER_OS_CLOUD_AGENTS_AND_A2A_2027.md",
        "docs/12_MCP_AGENT_INTEGRATION.md",
        "docs/27_2027_REGULATORY_AND_MARKET_READINESS.md",
        "docs/29_TOKEN_AND_QUOTA_OPTIMIZATION_PLAYBOOK.md",
    ):
        doc_path = ROOT / rel
        if doc_path.is_file():
            doc_text = doc_path.read_text(encoding="utf-8")
            m_ver = re.search(r'^version:\s*"([^"]+)"', doc_text, re.MULTILINE)
            if not m_ver or m_ver.group(1) != expected:
                errors.append(f"{rel}: version в frontmatter расходится с {expected}")
    eval_md = ROOT / "docs" / "evaluation.md"
    if eval_md.is_file():
        text_eval = eval_md.read_text(encoding="utf-8")
        meval = re.search(r"Реализация сверена с v([0-9]+\.[0-9]+\.[0-9]+)", text_eval)
        if not meval or meval.group(1) != expected:
            errors.append(f"docs/evaluation.md: строка сверки реализации расходится с v{expected}")
    return errors


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    if "--evidence" in args:
        idx = args.index("--evidence")
        if idx + 1 >= len(args):
            sys.stderr.write("Ошибки lint_claims: не указан путь после --evidence\n")
            return 1
        ev_path = Path(args[idx + 1])
        tag_val: str | None = None
        if "--tag" in args:
            tidx = args.index("--tag")
            if tidx + 1 >= len(args):
                sys.stderr.write("Ошибки lint_claims: не указан тег после --tag\n")
                return 1
            tag_val = args[tidx + 1]
        ev_errors = check_evidence_tag_sync(ev_path, tag_val)
        if ev_errors:
            sys.stderr.write("Ошибки lint_claims:\n" + "\n".join(f"- {e}" for e in ev_errors) + "\n")
            return 1
        print(f"LINT_CLAIMS OK (evidence={ev_path.name}, tag={tag_val or 'latest'})")
        return 0
    if args:
        n_phrases, claim_hits = check_banned_claims([Path(a) for a in args])
        if claim_hits:
            sys.stderr.write("Ошибки lint_claims:\n" + "\n".join(f"- {e}" for e in claim_hits) + "\n")
            return 1
        print(f"LINT_CLAIMS OK (targets={len(args)}, шаблонов={n_phrases})")
        return 0

    n_phrases, claim_hits = check_banned_claims()
    ver_hits = check_version_sync() + check_mutation_counts() + check_doc_version_headers()
    for module in ("interfaces", "application"):
        for source in (ROOT / "src/hh_agent" / module).rglob("*.py"):
            if re.search(r"8-фактор|МРОТ[ -]2026(?!/)", source.read_text(encoding="utf-8")):
                ver_hits.append(f"{source.name}: устаревшее описание факторов риска или МРОТ")
    if "TXT, MD, HTML, JSON или CSV" not in (ROOT / "README.md").read_text(encoding="utf-8"):
        ver_hits.append("README.md: неполный список форматов VacancyInbox")
    skip_hits = check_no_skipped_tests()
    range_hits = check_claims_registry_range()
    mcp_hits = check_mcp_tool_count_sync()
    holdout_hits = check_holdout_sha_sync()
    api_pivot_hits = check_api_pivot_claims()
    ref_hits = check_claims_test_references()
    errors = [*claim_hits, *ver_hits, *skip_hits, *range_hits, *mcp_hits, *holdout_hits, *api_pivot_hits, *ref_hits]
    if errors:
        sys.stderr.write("Ошибки lint_claims:\n" + "\n".join(f"- {e}" for e in errors) + "\n")
        return 1
    print(f"LINT_CLAIMS OK: шаблонов={n_phrases}, версии синхронны, реестр C-01..C-NN актуален, MCP=28, holdout SHA-256 подтверждён, пропущенных тестов=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
