"""Property-based инварианты (чистый stdlib), mock-HTTP тесты, MCP-контракт и codex-live (v1.6.0)."""

from __future__ import annotations

import io
import json
import random
import threading
import tomllib
import urllib.error
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.calibration import IsotonicCalibrator, SplitConformalClassifier
from hh_agent.application.online_quota import OnlineQuotaAllocator
from hh_agent.application.sandbox_eval import SandboxConfig, SandboxEvaluator, SandboxItem
from hh_agent.domain.errors import HumanInterventionRequired, SecurityViolationError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    BanditArmStats,
    SearchQuerySpec,
    VacancyTier,
)
from hh_agent.domain.salary_tax import annual_tax, gross_for_net, net_monthly
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient, TokenBucketRateLimiter
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider, OpenAICompatibleLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, vacancy_from_dict
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces import cli
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.safety.jcs_merkle import build_journal_merkle, canonicalize_jcs, inclusion_proof, verify_inclusion

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PII = ("Алексей Смирнов", "a.smirnov@example.ru", "+7 (999) 123-45-67", "@alex_smirnov_dev")


# --- 1. Randomized property-based invariants (pure stdlib, CI-safe) ---


def test_property_jcs_merkle_roundtrip_and_tamper_detection() -> None:
    rng = random.Random(20261227)  # noqa: S311
    for trial in range(40):
        size = rng.randint(1, 20)
        records = [
            {"id": i, "state": rng.choice(["A", "B", "C"]), "score": round(rng.random(), 4), "text": f"запись_{trial}_{i}"}
            for i in range(size)
        ]
        # JCS determinism independent of insertion order
        shuffled_keys = [{k: r[k] for k in rng.sample(list(r.keys()), len(r))} for r in records]
        assert canonicalize_jcs(records[0]) == canonicalize_jcs(shuffled_keys[0])

        root_hex, leaves = build_journal_merkle(records)
        root_bytes = bytes.fromhex(root_hex)
        idx = rng.randrange(size)
        proof = inclusion_proof(idx, leaves)
        assert verify_inclusion(leaves[idx], idx, size, proof, root_bytes) is True

        # Any single-bit mutation invalidates the proof
        tampered = bytes([leaves[idx][0] ^ 0x01]) + leaves[idx][1:]
        assert verify_inclusion(tampered, idx, size, proof, root_bytes) is False


def test_property_online_quota_prefix_guard_invariant() -> None:
    rng = random.Random(42)  # noqa: S311
    tiers_all = list(VacancyTier)
    shares = {t: 1.0 / len(tiers_all) for t in tiers_all}
    for _ in range(50):
        cap = rng.randint(1, 15)
        alloc = OnlineQuotaAllocator(daily_cap=cap, tier_shares=shares)
        n_items = rng.randint(5, 40)
        accepted = 0
        for i in range(n_items):
            s = rng.random()
            tier = rng.choice(tiers_all)
            decision = alloc.decide(f"vac_{i}", tier, s)
            if decision.accepted:
                accepted += 1
            assert accepted <= cap


def test_property_isotonic_calibrator_monotonicity_and_bounds() -> None:
    rng = random.Random(1337)  # noqa: S311
    for _ in range(50):
        n = rng.randint(5, 40)
        scores = [rng.random() for _ in range(n)]
        labels = [float(rng.randint(0, 1)) for _ in range(n)]
        cal = IsotonicCalibrator()
        report = cal.fit(scores, labels)
        assert 0.0 <= report.brier_score <= 1.0
        assert 0.0 <= report.ece <= 1.0
        grid = [i / 20.0 for i in range(21)]
        preds = [cal.predict_proba(x) for x in grid]
        for a, b in zip(preds, preds[1:], strict=False):
            assert 0.0 <= a <= b <= 1.0


def test_property_split_conformal_empirical_coverage() -> None:
    rng = random.Random(99)  # noqa: S311
    alpha = 0.15
    hits = 0
    total = 0
    for _ in range(30):
        n = 40
        cal_x = [rng.random() for _ in range(n)]
        cal_y = [1 if x + rng.gauss(0, 0.15) >= 0.5 else 0 for x in cal_x]
        cf = SplitConformalClassifier()
        meta = cf.fit(cal_x, cal_y, alpha=alpha)
        assert meta["low_sample_warning"] == 0.0
        for _ in range(10):
            tx = rng.random()
            ty = 1 if tx + rng.gauss(0, 0.15) >= 0.5 else 0
            if ty in cf.predict_set(tx):
                hits += 1
            total += 1
    assert (hits / total) >= (1.0 - alpha - 0.05)


def test_property_progressive_ndfl_monotonic_and_continuous() -> None:
    rng = random.Random(7)  # noqa: S311
    samples = sorted(
        {0, 2_400_000, 5_000_000, 20_000_000, 50_000_000, 100_000_000}
        | {rng.randint(1, 80_000_000) for _ in range(194)}
    )
    taxes = [annual_tax(v) for v in samples]
    for a, b in zip(taxes, taxes[1:], strict=False):
        assert a <= b
    for sal in range(50_000, 1_500_000, 50_000):
        assert net_monthly(sal) < sal
        assert net_monthly(gross_for_net(sal)) >= sal - 100


def test_property_bandit_incremental_pulls_exact_one() -> None:
    rng = random.Random(2027)  # noqa: S311
    seqs = [
        [ApplicationState.VIEWED, ApplicationState.CHAT_AI_FOLLOWUP, ApplicationState.INVITED],
        [ApplicationState.VIEWED, ApplicationState.REJECTED],
        [ApplicationState.INVITED],
        [ApplicationState.REJECTED],
    ]
    for _ in range(30):
        seq = rng.choice(seqs)
        arm = BanditArmStats("r::s", "r", "s", 1.0, 1.0, 0.5, 0)
        prev: ApplicationState | None = ApplicationState.SUBMITTED
        counted = False
        for step in seq:
            updated = ThompsonSamplingRouter.update_arm_incremental(
                arm, step, prev_outcome=prev, pull_already_counted=counted
            )
            if updated.pulls > arm.pulls:
                counted = True
            arm = updated
            prev = step
        assert arm.pulls == 1


# --- 2. Offline mock-HTTP tests for LLM provider & OfficialHHApiClient ---


def test_openai_compatible_llm_pii_redaction_cache_retry_and_ru_cloud_guard(tmp_path: Path) -> None:
    seen_payloads: list[str] = []
    attempts = {"count": 0}

    class _MockLLMHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            _ = (format, args)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_payloads.append(body["messages"][1]["content"])
            attempts["count"] += 1
            if attempts["count"] == 1:
                self.send_response(500)
                self.end_headers()
                return
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": f"Echo: {body['messages'][1]['content']}",
                        }
                    }
                ]
            }
            raw = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockLLMHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        db_path = tmp_path / "llm_cache.db"
        with SQLiteStateRepository(db_path) as repo:
            provider = OpenAICompatibleLLMProvider(
                base_url=f"http://127.0.0.1:{port}/v1",
                api_key="local-demo",
                model="qwen2.5:7b",
                max_retries=1,
                allow_private_url=True,
                ru_cloud_only=True,
                cache_repo=repo,
            )
            msg = "Контакт: user@example.ru и +7 (999) 111-22-33"
            out1 = provider._chat("system", msg, known_names=["Алексей Смирнов"])
            assert "user@example.ru" not in seen_payloads[0]
            assert "+7 (999) 111-22-33" not in seen_payloads[0]
            assert "user@example.ru" in out1
            # Second identical call hits SQLite cache (no extra HTTP call)
            count_before = attempts["count"]
            out2 = provider._chat("system", msg, known_names=["Алексей Смирнов"])
            assert out2 == out1
            assert attempts["count"] == count_before
    finally:
        server.shutdown()
        server.server_close()

    with pytest.raises(SecurityViolationError):
        OpenAICompatibleLLMProvider(
            base_url="https://api.openai.com/v1",
            api_key="unused",
            model="gpt-x",
            allow_private_url=False,
            ru_cloud_only=True,
        )


def test_hh_api_client_403_captcha_429_and_hydration(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OfficialHHApiClient(
        access_token="demo-tok",
        rate_limiter=TokenBucketRateLimiter(rps=100.0, burst=100, jitter_seconds=0.0),
        max_retries=2,
    )

    class _FakeResp:
        def __init__(self, data: dict[str, Any]) -> None:
            self._raw = json.dumps(data).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            _ = args

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        _ = (args, kwargs)
        raise urllib.error.HTTPError("https://api.hh.ru/vacancies", 403, "Forbidden", {}, io.BytesIO(b"captcha_required"))  # type: ignore[arg-type]

    monkeypatch.setattr("urllib.request.urlopen", _forbidden)
    with pytest.raises(HumanInterventionRequired, match="HH_API_FORBIDDEN_OR_CAPTCHA"):
        client.fetch_vacancies(SearchQuerySpec(text="Python"))

    calls = {"n": 0}

    def _retry_then_ok(req: Any, timeout: float = 20) -> _FakeResp:
        _ = timeout
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {"Retry-After": "0"}, io.BytesIO(b"rate"))  # type: ignore[arg-type]
        if "/vacancies/123" in req.full_url:
            return _FakeResp(
                {
                    "id": "123",
                    "name": "Python Developer",
                    "employer": {"id": "e1", "name": "Demo"},
                    "area": {"name": "Москва"},
                    "work_format": [{"id": "REMOTE"}],
                    "key_skills": [{"name": "Python"}],
                    "description": "<p>Python &lt;b&gt;API&lt;/b&gt;</p>",
                    "published_at": "2026-12-25T10:00:00+03:00",
                }
            )
        return _FakeResp(
            {
                "items": [
                    {
                        "id": "123",
                        "name": "Python Developer",
                        "employer": {"id": "e1", "name": "Demo"},
                        "area": {"name": "Москва"},
                        "published_at": "2026-12-25T10:00:00+03:00",
                        "snippet": {"requirement": "Python"},
                    }
                ]
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", _retry_then_ok)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    vacs = client.fetch_vacancies_hydrated(SearchQuerySpec(text="Python"), detail_limit=1)
    assert len(vacs) == 1
    assert vacs[0].work_format == "remote"
    assert "<b>API</b>" in vacs[0].description


# --- 3. Full MCP 28-tool contract + Zero-PII resources/prompts ---


def test_mcp_24_tools_full_contract_and_zero_pii() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    tools = reg.list_tools()
    assert len(tools) == 28
    for tool in tools:
        ann = tool["annotations"]
        assert ann["readOnlyHint"] is True
        assert ann["destructiveHint"] is False
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        for prop_name, prop_spec in (schema.get("properties") or {}).items():
            if prop_spec.get("type") == "array":
                assert "items" in prop_spec, f"{tool['name']}.{prop_name} missing array items"

    resources = reg.list_resources()
    assert len(resources) == 6
    for res in resources:
        resp = reg.handle_message({"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": res["uri"]}})
        assert resp is not None and "result" in resp
        blob = json.dumps(resp["result"], ensure_ascii=False)
        for pii in FORBIDDEN_PII:
            assert pii not in blob, f"PII leak in {res['uri']}"

    tpl_resp = reg.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": f"hh-agent://slots/{profile.resume_slots[0].resume_id}"}}
    )
    assert tpl_resp is not None and "result" in tpl_resp
    prompts = reg.list_prompts()
    assert len(prompts) == 4


# --- 4. codex-live config + multidomain sandbox evaluation ---


def test_codex_live_mcp_config_and_multidomain_sandbox(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["mcp-config", "--client", "codex-live", "--port", "8787", "--env-file", ".env"])
    assert rc == 0
    rendered = capsys.readouterr().out
    parsed = tomllib.loads(rendered)
    srv = parsed["mcp_servers"]["hh-agent"]
    assert srv["command"] == "hh-agent"
    assert srv["args"][0] == "mcp-bridge"
    assert "http://127.0.0.1:8787/mcp" in srv["args"]
    assert "Authorization" not in rendered

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    raw_items = load_json(ROOT / "data" / "fixtures" / "sandbox_multidomain.json")
    assert len(raw_items) == 30
    assert len({item["domain"] for item in raw_items}) == 6
    sb_items = [
        SandboxItem(vacancy=vacancy_from_dict(x["vacancy"]), ground_truth_outcome=x["ground_truth_outcome"])
        for x in raw_items
    ]
    evaluator = SandboxEvaluator(LocalHeuristicLLMProvider)
    cfg = SandboxConfig(name="multidomain_v160", policy=ApplicationPolicy())
    metrics = evaluator.evaluate_config(cfg, sb_items, profile, k=5, now=datetime(2026, 12, 26, 15, 0, tzinfo=UTC))
    assert 0.0 <= metrics.ndcg_at_k <= 1.0
    assert 0 <= metrics.llm_calls <= metrics.total_vacancies
