"""Тесты гигиены репозитория, SHA-пиннинга workflows и сборки GitHub Pages."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

import hh_agent

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"repo_script_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_version_sync_three_way() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    mcp = (ROOT / "src" / "hh_agent" / "interfaces" / "mcp_server.py").read_text(encoding="utf-8")
    citation = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    m_py = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    m_mcp = re.search(r'"serverInfo":\s*\{"name":\s*"hh-agent",\s*"version":\s*"([^"]+)"\}', mcp)
    m_cit = re.search(r'^version:\s*"([^"]+)"', citation, re.MULTILINE)
    assert m_py is not None and m_mcp is not None and m_cit is not None
    assert hh_agent.__version__ == m_py.group(1) == m_mcp.group(1) == m_cit.group(1)
    for rel in (
        "README.en.md",
        "AGENTS.md",
        "SUPPORT.md",
        "CITATION.cff",
        "docs/README.md",
        "docs/adr/README.md",
        "docs/assets/logo.svg",
        "docs/assets/logo-on-dark.svg",
        "start-docker.ps1",
        "start-docker.sh",
    ):
        assert (ROOT / rel).is_file(), f"Missing expected repo asset: {rel}"


def test_markdown_links_and_lint_claims_pass() -> None:
    check_links = _load_script("check_markdown_links")
    lint_claims = _load_script("lint_claims")
    assert check_links.check_markdown_links(ROOT) == []
    assert lint_claims.main([]) == 0


def test_build_and_verify_github_pages_site(tmp_path: Path) -> None:
    build_site = _load_script("build_site")
    verify_site = _load_script("verify_site")
    lint_claims = _load_script("lint_claims")

    site_out = tmp_path / "_site"
    summary = build_site.build_site(site_out)
    assert summary["version"] == hh_agent.__version__
    assert verify_site.verify_site(site_out) == []
    assert lint_claims.main([str(site_out)]) == 0


def test_site_build_refuses_to_remove_unrelated_files(tmp_path: Path) -> None:
    build_site = _load_script("build_site")
    private = tmp_path / "notes.txt"
    private.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="пустой каталог"):
        build_site.build_site(tmp_path)
    assert private.read_text(encoding="utf-8") == "keep"

    target = tmp_path / "site"
    build_site.build_site(target)
    build_site.build_site(target)
    notes = target / "demo" / "notes.txt"
    notes.write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="посторонний файл"):
        build_site.build_site(target)
    assert notes.read_text(encoding="utf-8") == "keep"


def test_workflow_actions_are_sha_pinned() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    assert {w.name for w in workflows} >= {"ci.yml", "codeql.yml", "scorecard.yml", "pages.yml"}
    uses_re = re.compile(r"^\s*(?:-\s*)?uses:\s*([^\s#]+)", re.MULTILINE)
    sha_pin_re = re.compile(r"@[0-9a-f]{40}$")
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        refs = uses_re.findall(text)
        assert refs, f"{wf.name}: не найдено ни одного uses:"
        for ref in refs:
            assert sha_pin_re.search(ref), f"{wf.name}: action не закреплён полным SHA: {ref}"
