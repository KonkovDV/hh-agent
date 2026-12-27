"""AST-проверки архитектурной изоляции и комплаенса (паттерн KonkovDV/DeftSort/test_compliance.py)."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "hh_agent"

_BANNED_IMPORTS = frozenset(
    {
        "playwright",
        "selenium",
        "undetected_chromedriver",
        "puppeteer",
        "twocaptcha",
        "anticaptcha",
        "curl_cffi",
        "cloudscraper",
    }
)
_BANNED_CALLS = frozenset({"eval", "exec"})
_BANNED_UA_SUBSTRINGS = ("hh-android", "dalvik/", "2captcha")


def _imports_in_file(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_no_stealth_captcha_or_spoofing_in_source_ast() -> None:
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert py_files
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        rel = path.relative_to(SRC_ROOT).as_posix()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    assert top not in _BANNED_IMPORTS, f"Запрещённый импорт {top} в {rel}"
                    assert top != "subprocess", f"Запрещённый импорт subprocess в {rel}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                assert top not in _BANNED_IMPORTS, f"Запрещённый импорт {top} в {rel}"
                assert top != "subprocess", f"Запрещённый импорт subprocess в {rel}"
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in _BANNED_CALLS:
                    raise AssertionError(f"Запрещённый вызов {node.func.id}() в {rel}:{node.lineno}")
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "system"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                ):
                    raise AssertionError(f"Запрещённый вызов os.system() в {rel}:{node.lineno}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                low = node.value.lower()
                for marker in _BANNED_UA_SUBSTRINGS:
                    assert marker not in low, f"Запрещённый литерал {marker!r} в {rel}:{node.lineno}"


def test_notary_is_isolated_from_application_layer() -> None:
    notary_path = SRC_ROOT / "safety" / "notary.py"
    imports = _imports_in_file(notary_path)
    for mod in imports:
        assert not mod.startswith("hh_agent.application"), (
            f"Нотариус обязан быть изолирован от application, найден импорт: {mod}"
        )


def test_domain_layer_purity() -> None:
    domain_dir = SRC_ROOT / "domain"
    forbidden_prefixes = ("hh_agent.application", "hh_agent.infrastructure", "hh_agent.interfaces")
    for path in sorted(domain_dir.glob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith(forbidden_prefixes), (
                f"Нарушение чистоты domain в {path.name}: импорт {mod}"
            )


def test_hexagonal_layer_boundaries() -> None:
    """Фиксирует направление зависимостей: domain <- safety <- application <- infrastructure <- interfaces."""
    # Единственные задокументированные lazy-fallback импорты LocalHeuristicLLMProvider.
    allowed_app_infra = {
        ("hh_engine_twin.py", "hh_agent.infrastructure.llm_providers"),
        ("interview_prep.py", "hh_agent.infrastructure.llm_providers"),
    }
    for path in sorted((SRC_ROOT / "safety").glob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith(("hh_agent.application", "hh_agent.infrastructure", "hh_agent.interfaces")), (
                f"Нарушение границы safety в {path.name}: импорт {mod}"
            )
    for path in sorted((SRC_ROOT / "application").glob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith("hh_agent.interfaces"), (
                f"Нарушение границы application в {path.name}: импорт {mod}"
            )
            if mod.startswith("hh_agent.infrastructure"):
                assert (path.name, mod) in allowed_app_infra, (
                    f"Неожиданный импорт вверх application -> infrastructure в {path.name}: {mod}"
                )
    for path in sorted((SRC_ROOT / "infrastructure").glob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith("hh_agent.interfaces"), (
                f"Нарушение границы infrastructure в {path.name}: импорт {mod}"
            )
