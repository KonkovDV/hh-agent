"""AST-проверки гексагональных границ слоёв и изоляции нотариуса."""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src" / "hh_agent"
_BANNED_CALLS = frozenset({"eval", "exec"})
_BANNED_IMPORTS = frozenset(
    {
        "subprocess",
        "playwright",
        "selenium",
        "2captcha",
        "twocaptcha",
        "cloudscraper",
        "undetected_chromedriver",
    }
)


def _imports_in_file(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    rel_parts = path.relative_to(SRC_ROOT).with_suffix("").parts
    pkg_parts = ("hh_agent", *rel_parts[:-1])
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            base = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
            target = ".".join((*base, *(node.module.split(".") if node.module else ())))
            if target:
                found.add(target)
            for alias in node.names:
                if alias.name != "*":
                    found.add(f"{target}.{alias.name}" if target else alias.name)
    return found


def test_no_shell_or_eval_calls_in_source_ast() -> None:
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert py_files
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        rel = path.relative_to(SRC_ROOT).as_posix()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0].lower()
                    assert top not in _BANNED_IMPORTS, f"Запрещённый импорт {top} в {rel}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0].lower()
                assert top not in _BANNED_IMPORTS, f"Запрещённый импорт {top} в {rel}"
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
    for path in sorted(domain_dir.rglob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith(forbidden_prefixes), (
                f"Нарушение чистоты domain в {path.name}: импорт {mod}"
            )


def test_hexagonal_layer_boundaries() -> None:
    """Фиксирует направление зависимостей: domain <- safety <- application <- infrastructure <- interfaces."""
    for path in sorted((SRC_ROOT / "safety").rglob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith(("hh_agent.application", "hh_agent.infrastructure", "hh_agent.interfaces")), (
                f"Нарушение границы safety в {path.name}: импорт {mod}"
            )
    for path in sorted((SRC_ROOT / "application").rglob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith(("hh_agent.interfaces", "hh_agent.infrastructure")), (
                f"Нарушение границы application в {path.name}: импорт {mod}"
            )
    for path in sorted((SRC_ROOT / "infrastructure").rglob("*.py")):
        for mod in _imports_in_file(path):
            assert not mod.startswith("hh_agent.interfaces"), (
                f"Нарушение границы infrastructure в {path.name}: импорт {mod}"
            )


def test_all_fixtures_are_fictitious() -> None:
    """Проверяет ВСЕ data/fixtures/*.json на отсутствие реальных брендов и организаций."""
    fixtures = sorted((ROOT / "data" / "fixtures").glob("*.json"))
    assert len(fixtures) >= 5
    forbidden = (
        "фмба",
        "цсп",
        "fmba",
        "emp_csp",
        "сбер",
        "яндекс",
        "ozon",
        "т-банк",
        "тинькофф",
        "авито",
    )
    for fx in fixtures:
        low = json.dumps(json.loads(fx.read_text(encoding="utf-8")), ensure_ascii=False).casefold()
        for token in forbidden:
            assert token not in low, f"{fx.name}: найдена запрещённая подстрока {token!r}"
