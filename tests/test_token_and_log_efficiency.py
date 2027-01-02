"""Тесты инструментов экономии токенов и квоты (`log_distill`, `code_slice`, `gen_repo_map`, `agent_gate`)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str) -> ModuleType:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"hh_script_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_log_distill_collapses_gh_watch_frames_and_redacts_secrets() -> None:
    log_distill = _load_script("log_distill")
    frames = []
    for i in range(40):
        frames.append("Refreshing checks status every 30 seconds. Press Ctrl+C to quit.")
        frames.append(f"test (3.12)\tpending\t{i}s\thttps://example.invalid/run")
        frames.append("lint-and-typecheck\tpass\t20s")
    frames.append("Refreshing checks status every 30 seconds. Press Ctrl+C to quit.")
    frames.append("test (3.12)\tpass\t1m20s")
    frames.append("Authorization: Bearer super_secret_token_123456")
    frames.append("token=ghp_1234567890abcdefghijklmnop")
    frames.append("OPENAI_API_KEY=sk-1234567890abcdefghijklmnopqrst")
    frames.append("HH_AGENT_MCP_TOKEN=abcdef1234567890")
    frames.append("contact: user@example.com +7 (999) 123-45-67")

    rep = log_distill.distill_log("\n".join(frames), profile="auto")
    assert rep["profile"] == "ci"
    assert rep["savings_pct"] >= 85.0
    assert "collapsed 40 watch refresh frame(s)" in rep["text"]
    assert "test (3.12)\tpass\t1m20s" in rep["text"]
    for secret in ("super_secret_token_123456", "ghp_1234567890", "sk-1234567890", "abcdef1234567890", "user@example.com", "123-45-67"):
        assert secret not in rep["text"]


def test_log_distill_pytest_build_ansi_and_dedup() -> None:
    log_distill = _load_script("log_distill")
    pytest_raw = "\n".join(
        [
            "\x1b[31m=== FAILURES ===\x1b[0m",
            "___ test_broken ___",
            *[f'  File "/usr/lib/python3.12/site-packages/pluggy/_callers.py", line {i}, in _multicall' for i in range(15)],
            '  File "src/hh_agent/application/scoring.py", line 42, in score',
            "    assert value == 1",
            "E   AssertionError: assert 0 == 1",
            "=== short test summary info ===",
            "FAILED tests/test_scoring.py::test_broken - AssertionError: assert 0 == 1",
            "1 failed, 10 passed in 2.34s",
        ]
    )
    rep_pt = log_distill.distill_log(pytest_raw, profile="auto")
    assert rep_pt["profile"] == "pytest"
    assert "\x1b[" not in rep_pt["text"]
    assert "library traceback line(s)" in rep_pt["text"]
    assert "src/hh_agent/application/scoring.py" in rep_pt["text"]
    assert "AssertionError" in rep_pt["text"]

    build_raw = "\n".join(
        [f"copying src/mod_{i}.py -> build/mod_{i}.py" for i in range(120)]
        + [f"adding 'hh_agent/mod_{i}.py'" for i in range(80)]
        + ["Successfully built hh_agent-1.21.1-py3-none-any.whl"]
    )
    rep_b = log_distill.distill_log(build_raw, profile="auto")
    assert rep_b["profile"] == "build"
    assert rep_b["savings_pct"] >= 80.0
    assert "Successfully built hh_agent-1.21.1-py3-none-any.whl" in rep_b["text"]

    cr_text = "progress 10%\rprogress 50%\rprogress 100%\n"
    assert log_distill.strip_ansi_and_cr(cr_text) == "progress 100%\n"


def test_code_slice_outline_symbol_refs_and_repo_map_query(tmp_path: Path) -> None:
    code_slice = _load_script("code_slice")
    gen_repo_map = _load_script("gen_repo_map")
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""Demo module."""\n'
        "import json\n"
        "import math\n"
        "from pathlib import Path\n\n"
        "def helper(x: int) -> float:\n"
        '    """Compute root."""\n'
        "    return math.sqrt(x)\n\n"
        "def _private() -> str:\n"
        '    return "helper is only in a string"\n\n'
        "class Box:\n"
        "    def dump(self, p: Path) -> None:\n"
        "        p.write_text(json.dumps(helper(9)), encoding='utf-8')\n",
        encoding="utf-8",
    )

    outline = code_slice.outline_file(sample)
    assert any("def helper(x: int) -> float" in line and "Compute root." in line for line in outline)
    assert all("_private" not in line for line in outline)
    assert all("sqrt" not in line for line in outline)

    sliced = code_slice.slice_symbol(sample, "helper", with_imports=True)
    assert "import math" in sliced
    assert "import json" not in sliced
    assert "return math.sqrt(x)" in sliced

    refs = code_slice.find_references("helper", base_dir=tmp_path, root=tmp_path)
    assert any("p.write_text" in hit for hit in refs)
    assert all("only in a string" not in hit for hit in refs)

    rmap = gen_repo_map.build_repo_map(ROOT, subdirs=("src/hh_agent/application",), with_ranges=True, query="blind_eval")
    assert "blind_eval.py" in rmap
    assert "-" in rmap


def test_context_audit_and_agent_gate_distilled_failure() -> None:
    budget = _load_script("check_skill_budget")
    gate = _load_script("agent_gate")

    audit = budget.build_context_audit(ROOT)
    assert audit["skills_ok"] is True
    assert audit["mcp_core_savings_pct"] > 50.0
    assert audit["agents_md_lines"] <= 60
    assert audit["mcp_core_tools"] == 8 and audit["mcp_full_tools"] == 28

    raw_err = "\n".join(
        [
            "=== FAILURES ===",
            *[f'  File "/tmp/site-packages/_pytest/runner.py", line {i}, in run' for i in range(12)],
            '  File "tests/test_x.py", line 5, in test_x',
            "E   AssertionError: boom token=ghp_1234567890abcdefghijklmnop",
        ]
    )
    rep = gate.format_compact_report(
        "fast",
        [gate.GateOutcome("pytest_fast", False, 1, 1.2, raw_err)],
        1.2,
    )
    assert rep["ok"] is False
    err_text = rep["failures"][0]["err"]
    assert "AssertionError: boom" in err_text
    assert "ghp_1234567890" not in err_text


def test_aud01_aud02_aud08_run_check_distill_quoted_secrets_and_code_slice_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _load_script("agent_gate")
    log_distill = _load_script("log_distill")
    code_slice = _load_script("code_slice")

    long_stdout = "\n".join(
        [
            "=== FAILURES ===",
            "___ test_deep_failure ___",
            *[f'  File "/usr/lib/python3.12/site-packages/_pytest/runner.py", line {i}, in run' for i in range(25)],
            '  File "src/hh_agent/application/scoring.py", line 10, in score',
            'E   AssertionError: deep_boom HH_AGENT_MCP_TOKEN="quoted_tok_123456"',
            "=== short test summary info ===",
            "FAILED tests/test_scoring.py::test_deep_failure - AssertionError: deep_boom",
            "." * 450,
        ]
    )
    assert len(long_stdout) > 1000
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout=long_stdout, stderr=""),
    )
    outcome = gate._run_check(gate.GateCheck("pytest_fast", ("pytest",)), root=ROOT, env={})
    assert outcome.ok is False
    assert "AssertionError: deep_boom" in outcome.snippet
    assert "quoted_tok_123456" not in outcome.snippet

    watch_frames: list[str] = []
    for i in range(10):
        watch_frames.append("Refreshing checks status every 5 seconds.")
        watch_frames.append(f"X ci-job failed attempt {i}")
    watch_frames.extend(
        [
            "Refreshing checks status every 5 seconds.",
            "X ci-job failed final",
            'HH_AGENT_MCP_TOKEN="quoted_tok_123456"',
            "OPENAI_API_KEY='quoted_key_abcdef1234'",
            "Authorization: Basic dXNlcjpzZWNyZXRwYXNz",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIE_FAKE_KEY_BODY_123456\n-----END RSA PRIVATE KEY-----",
            "id=vac-89991234567 phone=79991234567 intl=+49 170 5556677",
        ]
    )
    rep = log_distill.distill_log("\n".join(watch_frames), profile="auto")
    assert rep["profile"] == "ci"
    assert rep["error_count"] == 1
    for secret in (
        "quoted_tok_123456",
        "quoted_key_abcdef1234",
        "dXNlcjpzZWNyZXRwYXNz",
        "MIIE_FAKE_KEY_BODY_123456",
        "79991234567",
        "5556677",
    ):
        assert secret not in rep["text"]
    assert "id=vac-89991234567" in rep["text"]

    with pytest.raises(ValueError, match="Invalid base_ref"):
        code_slice.map_diff_symbols("--output=evil", root=ROOT)
