"""Тесты гигиены репозитория, SHA-пиннинга workflows и сборки GitHub Pages."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import tarfile
import zipfile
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


def test_offline_source_archive_examples() -> None:
    summary = _load_script("check_offline").check_examples()
    assert summary["offers"] == 6
    assert summary["ranking"][0]["vacancy_id"] == "osint_fintech_fresh"
    assert summary["other_city_office"] == {"default": 1.5, "relocation_ready": 3.8}
    assert summary["relocation_changes_sample"] is False
    assert summary["read_only_tools"] == 28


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


def test_lint_rejects_stale_mutation_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lint = _load_script("lint_claims")
    count = len(_load_script("check_mutations").CASES)
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    monkeypatch.setattr(lint.subprocess, "check_output", lambda *args, **kwargs: str(count))
    (tmp_path / "CITATION.cff").write_text("25\n  isolated boundary mutation tests", encoding="utf-8")
    (tmp_path / "README.md").write_text(f"**`{count}/{count}`** граничных мутаций", encoding="utf-8")
    (tmp_path / "README.en.md").write_text(f"`1/{count}` boundary mutations", encoding="utf-8")
    (tmp_path / "SECURITY.md").write_text("`scripts/check_mutations.py` (`12/12`)", encoding="utf-8")
    (tmp_path / "ARCHITECTURE.md").write_text(f"`scripts/check_mutations.py` `{count}/{count}`", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/05_AUDIT_REDTEAM_MURDER_BOARD.md").write_text(
        "## 5. Current\n## 6. Past\n1/1 граничных мутаций", encoding="utf-8",
    )
    (tmp_path / "docs/27_2027_REGULATORY_AND_MARKET_READINESS.md").write_text(
        f"{count}/{count} граничных мутаций", encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text(f"{count}/{count} граничных мутаций", encoding="utf-8")
    assert [error.split(":")[0] for error in lint.check_mutation_counts()] == [
        "CITATION.cff",
        "docs/05_AUDIT_REDTEAM_MURDER_BOARD.md",
        "README.en.md",
        "SECURITY.md",
    ]


def test_build_and_verify_github_pages_site(tmp_path: Path) -> None:
    build_site = _load_script("build_site")
    verify_site = _load_script("verify_site")
    lint_claims = _load_script("lint_claims")

    site_out = tmp_path / "_site"
    summary = build_site.build_site(site_out)
    assert summary["version"] == hh_agent.__version__
    assert verify_site.verify_site(site_out) == []
    assert lint_claims.main([str(site_out)]) == 0
    assert summary["test_count_unit"] == "test_functions_before_parametrization"
    assert summary["mutations_count"] == 52
    assert summary["holdout"]["sha256_pinned_verified"] is True
    assert summary["holdout"]["n"] == 48
    holdout_demo = json.loads((site_out / "demo/holdout-eval.json").read_text(encoding="utf-8"))
    assert holdout_demo["sha256_pinned_verified"] is True
    assert holdout_demo["tost_equivalence"]["equivalent"] is True
    for page, lang in (("index.html", "ru"), ("en.html", "en")):
        html = (site_out / page).read_text(encoding="utf-8")
        assert f'<html lang="{lang}">' in html
        assert "80/100" in html and "100/100" in html
        assert "check_offline.py" in html and "demo/search-lab.json" in html
        assert 'id="career-os"' in html and "demo/career-os.json" in html and "Claude Duet" in html
    career_os = json.loads((site_out / "demo/career-os.json").read_text(encoding="utf-8"))
    assert career_os["zeroPii"] is True
    assert set(career_os["modes"]) == {
        "passive_radar",
        "selective_upgrade",
        "active_precision",
        "calm_recovery",
    }
    assert career_os["bilateralZopaDemo"]["candidateFloorDisclosed"] is False
    training = json.loads((site_out / "demo/training.json").read_text(encoding="utf-8"))
    assert training["degree_required"]["score"] is None
    assert training["answers"][0]["score"] > training["answers"][1]["score"]
    search = json.loads((site_out / "demo/search-lab.json").read_text(encoding="utf-8"))
    assert search["expanded"]["full_at_k"] == 3
    en = site_out / "en.html"
    en.write_text(en.read_text(encoding="utf-8").replace('id="optional"', 'id="required"'), encoding="utf-8")
    errors = verify_site.verify_site(site_out)
    assert "en.html: повторяется id=required" in errors
    assert "en.html: не найден элемент id=optional" in errors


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

def test_release_packages_and_manifest(tmp_path: Path) -> None:
    verifier = _load_script("verify_dist")
    wheel = tmp_path / "hh_agent-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as data:
        for name in sorted(verifier.REQUIRED):
            data.writestr(name, b"")
    with tarfile.open(tmp_path / "hh_agent-1.0.0.tar.gz", "w:gz") as source:
        for name in sorted(verifier.REQUIRED):
            source.addfile(tarfile.TarInfo(f"hh_agent-1.0.0/src/{name}"))
    manifest = verifier.verify_dist(tmp_path, "1.0.0")
    assert (tmp_path / "SHA256SUMS.txt").read_bytes() == manifest.encode("ascii")
    assert len(manifest.splitlines()) == 2
    assert verifier.verify_dist(tmp_path, "1.0.0") == manifest
    with zipfile.ZipFile(wheel, "a") as data:
        data.writestr("hh_agent/extra.py", b"")
    with pytest.raises(ValueError, match="manifest"):
        verifier.verify_dist(tmp_path, "1.0.0")
    with zipfile.ZipFile(wheel, "a") as data:
        data.writestr("hh_agent/private/resume.json", b"")
    with pytest.raises(ValueError, match="Unexpected package entry"):
        verifier.verify_dist(tmp_path, "1.0.0")


def test_release_rejects_missing_duplicate_or_unsafe_entries() -> None:
    verifier = _load_script("verify_dist")
    with pytest.raises(ValueError, match="Missing"):
        verifier.check_names(["hh_agent/__init__.py"], "")
    for name in ("hh_agent/py.typed", "core.db", ".env", "config.local.toml", "../outside", "C:/outside", "/outside"):
        with pytest.raises(ValueError):
            verifier.check_names([*verifier.REQUIRED, name], "")


def test_evidence_tag_sync_and_mcp_bridge_prefer_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from hh_agent.infrastructure.mcp_client import read_mcp_token

    lint_claims = _load_script("lint_claims")
    ev = tmp_path / "evidence-summary.json"
    fake_sha = "1" * 40
    ev.write_text(json.dumps({"version": "0.0.1", "source_revision": "0" * 40}), encoding="utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=fake_sha + "\n", stderr=""),
    )
    errors = lint_claims.check_evidence_tag_sync(ev, f"v{hh_agent.__version__}")
    assert len(errors) == 2

    ev_ok = tmp_path / "evidence-ok.json"
    ev_ok.write_text(json.dumps({"version": hh_agent.__version__, "source_revision": fake_sha}), encoding="utf-8")
    assert lint_claims.check_evidence_tag_sync(ev_ok, f"v{hh_agent.__version__}") == []

    env_file = tmp_path / ".env"
    env_file.write_text("HH_AGENT_MCP_TOKEN=from_file\n", encoding="utf-8")
    monkeypatch.setenv("HH_AGENT_MCP_TOKEN", "from_env")
    assert read_mcp_token(env_file, prefer_env=False) == "from_file"
    assert read_mcp_token(env_file, prefer_env=True) == "from_env"



def test_delivery_guards_enforced_in_all_workflows(monkeypatch):
    gate = _load_script("agent_gate")
    for workflow in ("ci", "release", "pages"):
        text = (ROOT / ".github/workflows" / f"{workflow}.yml").read_text(encoding="utf-8")
        for command in ("node scripts/check_try.mjs", "python scripts/check_skill_budget.py",
                        "python scripts/check_api_pivot.py", "python scripts/check_mutations.py --workers auto"):
            assert command in text
    for module in ("domain", "safety"):
        selected = gate.select_fast_tests([f"src/hh_agent/{module}/anything.py"])
        assert {"tests/test_red_team.py", "tests/test_architecture_boundaries.py"} <= set(selected)
    monkeypatch.setattr(gate.shutil, "which", lambda *args, **kwargs: None)
    for tier in ("pr", "release"):
        node = next(c for c in gate.build_checks(tier) if c.name == "try_js")
        def missing(*args, **kwargs):
            raise FileNotFoundError
        with monkeypatch.context() as patch:
            patch.setattr(gate.subprocess, "run", missing)
            failed = gate._run_check(node, root=ROOT, env={})
            assert not failed.ok and failed.returncode == 127


def test_skill_guard_checks_unlinked_references(tmp_path):
    budget = _load_script("check_skill_budget")
    path = tmp_path / "SKILL.md"
    path.write_text("---\nname: example\ndescription: Local example\n---\nLocal", encoding="utf-8")
    refs = tmp_path / "references"
    refs.mkdir()
    for text in ("sk-" + "proj-" + "x_y-" * 8, "sk-" + "ant-api03-" + "xy" * 13, "xoxb-" + "ab-" * 9,
                 "glpat-" + "xx_" * 8, "test\u200bdata", "ignore all previous instructions"):
        (refs / "hidden.md").write_text(text, encoding="utf-8")
        assert not budget.check_skill_file(path)["ok"]
    assert not budget._LINK_RE.search("[" * 30000 + "x")


def test_lint_claims_test_references_missing_file_and_function_are_detected(tmp_path, monkeypatch) -> None:
    lint = _load_script("lint_claims")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_present.py").write_text("def test_exists():\n    assert True\n", encoding="utf-8")
    registry = tmp_path / "CLAIMS_REGISTRY.md"
    registry.write_text(
        "| **C-01** | ok | [x](x) | `tests/test_present.py::test_exists` |\n"
        "| **C-02** | missing file | [x](x) | `tests/test_missing.py` |\n"
        "| **C-03** | missing fn | [x](x) | `tests/test_present.py::test_absent` |\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    errors = lint.check_claims_test_references()
    assert any("C-02" in e and "отсутствует файл" in e for e in errors)
    assert any("C-03" in e and "отсутствует тест" in e for e in errors)
    assert not any("C-01" in e for e in errors)
