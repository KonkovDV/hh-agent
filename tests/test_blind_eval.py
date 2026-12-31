"""Тесты слепой мультипрофессиональной разметки и правила выбора порядка C1/C2/C4."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.blind_eval import (
    BlindBundle,
    BlindEvalPair,
    RankingStrategy,
    ReconciledLabel,
    ReviewerLabel,
    ReviewerSheet,
    _cohen_kappas,
    _tie_averaged_ndcg,
    compute_bundle_sha256,
    evaluate_blind_bundle,
    export_blind_packet,
    reconcile_reviewer_sheets,
    reconciled_labels_from_dict,
    reconciled_labels_to_dict,
    reviewer_sheet_from_dict,
    validate_blind_bundle,
)
from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    CriterionEvaluation,
    FitBucket,
    JudgeReport,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    Verdict,
)
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.interfaces.cli import main

REF_TIME = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def _profile(
    email: str = "secret.candidate@example.org",
    phone: str = "+79990001122",
    telegram: str = "@secret_tg",
    full_name: str = "Секретный Кандидат",
) -> CandidateProfile:
    base = import_resume_text_to_profile(
        "Python-разработчик\nОпыт работы 5 лет\n- Разрабатывал сервисы на Python и PostgreSQL."
    )
    slots = tuple(replace(slot, updated_at=REF_TIME) for slot in base.resume_slots)
    return replace(base, full_name=full_name, email=email, phone=phone, telegram=telegram, resume_slots=slots)


def _vacancy(
    vid: str,
    title: str = "Python-разработчик",
    description: str = "Нужны Python и PostgreSQL.",
    salary_from: int = 250000,
    skills: tuple[str, ...] = ("Python", "PostgreSQL"),
) -> Vacancy:
    return Vacancy(
        vacancy_id=vid,
        employer_id=f"emp_{vid}",
        employer_name="Учебная компания",
        title=title,
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=skills,
        description=description,
        published_at=REF_TIME,
        salary=SalaryRange(from_amount=salary_from, to_amount=salary_from + 80000, currency="RUR", gross=False),
    )


def _label_map(bundle: BlindBundle, specs: dict[str, tuple[int, bool, bool]]) -> dict[str, ReconciledLabel]:
    result: dict[str, ReconciledLabel] = {}
    for pair in bundle.pairs:
        rel, mv, ug = specs[pair.pair_id]
        result[pair.pair_id] = ReconciledLabel(
            pair_id=pair.pair_id,
            relevance=rel,
            mandatory_violation=mv,
            has_unknown_gap=ug,
            status="unanimous",
            reviewer_a_relevance=rel,
            reviewer_b_relevance=rel,
            reviewer_a_mandatory_violation=mv,
            reviewer_b_mandatory_violation=mv,
            reviewer_a_has_unknown_gap=ug,
            reviewer_b_has_unknown_gap=ug,
        )
    return result


def test_blind_bundle_validation_and_zero_pii_export() -> None:
    prof_a = _profile()
    prof_a_v2 = replace(prof_a, candidate_id="cand_v2")
    vac1 = _vacancy("v1")
    vac2 = _vacancy("v2", title="Python Backend")
    vac3 = _vacancy("v3", title="Senior Python")

    bundle = BlindBundle(
        bundle_id="synthetic_pilot",
        data_origin="synthetic_fixture",
        pairs=(
            BlindEvalPair("p1", "python", "prof_a", prof_a, vac1, canonical_profile_id="canon_a", group_id="g1"),
            BlindEvalPair("p2", "python", "prof_a", prof_a, vac2, canonical_profile_id="canon_a", group_id="g2"),
            BlindEvalPair("p3", "python", "prof_a", prof_a, vac3, canonical_profile_id="canon_a", group_id="g3"),
        ),
    )
    validate_blind_bundle(bundle)
    sha1 = compute_bundle_sha256(bundle)
    reordered = BlindBundle(bundle.bundle_id, bundle.data_origin, tuple(reversed(bundle.pairs)))
    assert compute_bundle_sha256(reordered) == sha1

    # PII must neither affect the canonical hash nor leak into blind reviewer packets.
    prof_other_pii = _profile(
        email="other@example.org",
        phone="+70001112233",
        telegram="@other_handle",
        full_name="Другое Имя",
    )
    bundle_other_pii = BlindBundle(
        bundle.bundle_id,
        bundle.data_origin,
        tuple(replace(p, profile=prof_other_pii) for p in bundle.pairs),
    )
    assert compute_bundle_sha256(bundle_other_pii) == sha1

    pkt_a = export_blind_packet(bundle, reviewer_id="rev_a", seed=2026)
    pkt_b = export_blind_packet(bundle, reviewer_id="rev_b", seed=2026)
    assert pkt_a["dataset_sha256"] == sha1
    assert [row["pair_id"] for row in pkt_a["labels"]] != [row["pair_id"] for row in pkt_b["labels"]]
    dumped = json.dumps(pkt_a, ensure_ascii=False)
    for secret in ("secret.candidate@example.org", "+79990001122", "@secret_tg", "Секретный Кандидат"):
        assert secret not in dumped
    for forbidden_key in ("judge_score", "deterministic_score", "tier1_score", "bucket", "verdict"):
        assert forbidden_key not in dumped
    for row in pkt_a["labels"]:
        assert row["relevance"] is None
        assert row["mandatory_violation"] is None
        assert row["has_unknown_gap"] is None

    # Duplicate pair_id rejected.
    with pytest.raises(ValueError, match="DUPLICATE_PAIR_ID"):
        validate_blind_bundle(BlindBundle("b", "synth", (bundle.pairs[0], bundle.pairs[0])))

    # Same canonical profile + same vacancy under two resume versions rejected.
    dup_canon = BlindBundle(
        "b",
        "synth",
        (
            BlindEvalPair("p1", "python", "prof_a_v1", prof_a, vac1, canonical_profile_id="canon_a"),
            BlindEvalPair("p2", "python", "prof_a_v2", prof_a_v2, vac1, canonical_profile_id="canon_a"),
        ),
    )
    with pytest.raises(ValueError, match="DUPLICATE_CANONICAL_PROFILE_VACANCY"):
        validate_blind_bundle(dup_canon)

    # Same group spanning two professions rejected.
    cross_group = BlindBundle(
        "b",
        "synth",
        (
            BlindEvalPair("p1", "python", "prof_a", prof_a, vac1, group_id="shared_grp"),
            BlindEvalPair("p2", "sales", "prof_b", prof_a, vac2, group_id="shared_grp"),
        ),
    )
    with pytest.raises(ValueError, match="GROUP_SPANS_PROFESSIONS"):
        validate_blind_bundle(cross_group)


def test_dual_reviewer_reconciliation_kappa_and_fail_closed() -> None:
    prof = _profile()
    bundle = BlindBundle(
        bundle_id="b_kappa",
        data_origin="synthetic_fixture",
        pairs=tuple(
            BlindEvalPair(f"p{i}", "python" if i <= 3 else "java", "prof_1", prof, _vacancy(f"v{i}"))
            for i in range(1, 5)
        ),
    )
    sha = compute_bundle_sha256(bundle)

    # Analytical Cohen's kappa check on [0, 1, 2, 2] vs [0, 2, 2, 2]:
    # p_o = 3/4 = 0.75; A counts=(1,1,2), B counts=(1,0,3); p_e = (1*1 + 1*0 + 2*3)/16 = 7/16 = 0.4375
    # kappa = (0.75 - 0.4375) / (1 - 0.4375) = 5/9 ≈ 0.5556
    # Quadratic weights d(0,2)=d(2,0)=1, d(1,0)=d(1,2)=0.25:
    # num=0.25; den = 1*(1*3/4) + 0.25*(1*1/4) + 0.25*(1*3/4) + 1*(2*1/4) = 1.5
    # weighted_kappa = 1 - 0.25/1.5 = 5/6 ≈ 0.8333
    kappa, w_kappa = _cohen_kappas([0, 1, 2, 2], [0, 2, 2, 2])
    assert kappa == pytest.approx(0.5556, abs=1e-4)
    assert w_kappa == pytest.approx(0.8333, abs=1e-4)
    assert _cohen_kappas([2, 2, 2], [2, 2, 2]) == (None, None)

    sheet_a = ReviewerSheet(
        "rev_a",
        sha,
        (
            ReviewerLabel("p1", 0, True, False),
            ReviewerLabel("p2", 1, False, True),
            ReviewerLabel("p3", 2, False, False),
            ReviewerLabel("p4", 2, False, False),
        ),
    )
    sheet_b = ReviewerSheet(
        "rev_b",
        sha,
        (
            ReviewerLabel("p1", 0, True, False),
            ReviewerLabel("p2", 2, False, False),
            ReviewerLabel("p3", 2, False, False),
            ReviewerLabel("p4", 2, False, False),
        ),
    )

    with pytest.raises(ValueError, match="DISTINCT_REVIEWERS_REQUIRED"):
        reconcile_reviewer_sheets(bundle, sheet_a, replace(sheet_b, reviewer_id="rev_a"))
    with pytest.raises(ValueError, match="DATASET_SHA256_MISMATCH"):
        reconcile_reviewer_sheets(bundle, sheet_a, replace(sheet_b, dataset_sha256="0" * 64))
    with pytest.raises(ValueError, match="PAIR_SET_MISMATCH"):
        reconcile_reviewer_sheets(bundle, sheet_a, replace(sheet_b, labels=sheet_b.labels[:-1]))

    agreement, unresolved = reconcile_reviewer_sheets(bundle, sheet_a, sheet_b)
    assert agreement.exact_agreement_rate == 0.75
    assert agreement.cohen_kappa == pytest.approx(0.5556, abs=1e-4)
    assert agreement.quadratic_weighted_kappa == pytest.approx(0.8333, abs=1e-4)
    assert agreement.mandatory_violation_agreement_rate == 1.0
    assert agreement.disagreement_pair_ids == ("p2",)
    assert unresolved["p2"].status == "unresolved"
    assert unresolved["p2"].relevance is None

    with pytest.raises(ValueError, match="UNRESOLVED_DISAGREEMENTS"):
        evaluate_blind_bundle(bundle, unresolved, LocalHeuristicLLMProvider, ApplicationPolicy(), now=REF_TIME)

    _, reconciled = reconcile_reviewer_sheets(
        bundle,
        sheet_a,
        sheet_b,
        adjudications={"p2": ReviewerLabel("p2", 2, False, False, note="Арбитр подтвердил соответствие")},
    )
    assert reconciled["p2"].status == "adjudicated"
    assert reconciled["p2"].relevance == 2
    report = evaluate_blind_bundle(
        bundle,
        reconciled,
        LocalHeuristicLLMProvider,
        ApplicationPolicy(),
        now=REF_TIME,
        min_profiles_per_profession=1,
    )
    assert report.dataset_sha256 == sha


def test_blind_eval_zero_denominators_ties_and_c4_promotion_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    # Exact tie-averaged nDCG@5 when equal scores span past k=5.
    # Tied group of 6 items at score 0.5 with gains [3, 0, 0, 0, 0, 0]: avg gain = 0.5 at every rank 1..5.
    expected_dcg_5 = sum(0.5 / __import__("math").log2(i + 2) for i in range(5))
    assert _tie_averaged_ndcg([(0.5, 3.0)] + [(0.5, 0.0)] * 5, 5) == round(expected_dcg_5 / 3.0, 4)
    assert _tie_averaged_ndcg([(0.5, 0.0), (0.4, 0.0)], 5) is None

    prof = _profile()
    # Two profiles in python; vac_a scores higher on judge, vac_b scores higher on Tier1.
    # Force deterministic Tier1 and Judge scores so every C4 rejection branch is verified cleanly.
    pairs = (
        BlindEvalPair("p1_a", "python", "prof_1", prof, _vacancy("v1a")),
        BlindEvalPair("p1_b", "python", "prof_1", prof, _vacancy("v1b")),
        BlindEvalPair("p2_a", "python", "prof_2", prof, _vacancy("v2a")),
        BlindEvalPair("p2_b", "python", "prof_2", prof, _vacancy("v2b")),
    )
    bundle = BlindBundle("b_c4", "synthetic_fixture", pairs)
    policy = ApplicationPolicy(min_salary_rub=0, min_tier1_score=0.0)

    def fake_t1(self: object, vac: Vacancy, profile: CandidateProfile, now: datetime | None = None) -> object:
        scores = {"v1a": 0.4, "v1b": 0.9, "v2a": 0.4, "v2b": 0.9}
        return type("T1", (), {"score": scores[vac.vacancy_id]})()

    def fake_judge(self: object, vac: Vacancy, slot: ResumeSlot, profile: CandidateProfile) -> JudgeReport:
        scores = {"v1a": 0.95, "v1b": 0.30, "v2a": 0.95, "v2b": 0.30}
        buckets = {
            "v1a": FitBucket.STRONG_FIT,
            "v1b": FitBucket.SKIP,
            "v2a": FitBucket.STRONG_FIT,
            "v2b": FitBucket.CONSIDER,
        }
        ev = CriterionEvaluation("c1", "Python", True, False, Verdict.YES, "resume", ("f1",), "Python", "ok")
        return JudgeReport(
            vacancy_id=vac.vacancy_id,
            resume_id=slot.resume_id,
            evaluations=[ev] * 6,
            deterministic_score=scores[vac.vacancy_id],
            mandatory_pass_ratio=1.0,
            cutoff_failed=False,
            bucket=buckets[vac.vacancy_id],
            rubric_warnings=[],
            summary_50_words="ok",
            proactive_chat_gaps=[],
        )

    monkeypatch.setattr("hh_agent.application.scoring.Tier1HybridScorer.score", fake_t1)
    monkeypatch.setattr("hh_agent.application.mirror_judge.MirrorHHJudge.evaluate", fake_judge)

    # Zero-denominator check: all relevance=0 => tie_averaged_ndcg=None and false_exclusion_rate=None.
    zero_labels = _label_map(bundle, {p.pair_id: (0, False, False) for p in bundle.pairs})
    zero_report = evaluate_blind_bundle(
        bundle,
        zero_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(RankingStrategy("filtered_tier1", False), RankingStrategy("judge", True)),
        now=REF_TIME,
    )
    assert all(m.tie_averaged_ndcg is None for m in zero_report.profile_metrics)
    assert all(m.false_exclusion_rate is None for m in zero_report.profile_metrics)
    assert zero_report.decisions[0].decision == "keep_filtered_tier1"
    assert zero_report.decisions[0].reasons == ("INSUFFICIENT_PROFILES",)

    # Case 1: promote when judge strictly improves both profiles with no side effects.
    win_labels = _label_map(
        bundle,
        {
            "p1_a": (2, False, False),
            "p1_b": (0, False, False),
            "p2_a": (2, False, False),
            "p2_b": (0, False, False),
        },
    )
    win_report = evaluate_blind_bundle(
        bundle,
        win_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(
            RankingStrategy("filtered_tier1", False),
            RankingStrategy("judge", True),
            RankingStrategy("judge_tie", True, tier1_blend_weight=0.9),
        ),
        now=REF_TIME,
    )
    assert win_report.decisions[0].decision == "promote"
    assert win_report.decisions[0].selected_strategy == "judge"
    assert win_report.decisions[0].candidate_rejections["judge_tie"] == ("NO_MEAN_NDCG_GAIN",)

    # Case 2: keep_filtered_tier1 when fewer than 2 profiles are present.
    small_bundle = BlindBundle("b_small", "synthetic_fixture", pairs[:2])
    small_labels = {k: v for k, v in win_labels.items() if k.startswith("p1_")}
    small_report = evaluate_blind_bundle(
        small_bundle,
        small_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(RankingStrategy("filtered_tier1", False), RankingStrategy("judge", True)),
        now=REF_TIME,
        min_profiles_per_profession=2,
    )
    assert small_report.decisions[0].decision == "keep_filtered_tier1"
    assert small_report.decisions[0].reasons == ("INSUFFICIENT_PROFILES",)

    # Case 3: reject when prof_2 regresses (1.0->0.6309) even though prof_1 improves (0.6309->1.0).
    reg_labels = _label_map(
        bundle,
        {
            "p1_a": (2, False, False),
            "p1_b": (0, False, False),
            "p2_a": (0, False, False),
            "p2_b": (2, False, False),
        },
    )
    monkeypatch.setattr("hh_agent.application.mirror_judge.MirrorHHJudge.evaluate", fake_judge)
    reg_report = evaluate_blind_bundle(
        bundle,
        reg_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(RankingStrategy("filtered_tier1", False), RankingStrategy("judge", True)),
        now=REF_TIME,
    )
    assert "PROFILE_NDCG_REGRESSION" in reg_report.decisions[0].candidate_rejections["judge"]
    assert reg_report.decisions[0].decision == "keep_filtered_tier1"

    # Case 4: reject when apply_queue_threshold drops a suitable (relevance=2) SKIP vacancy.
    fe_labels = _label_map(
        bundle,
        {
            "p1_a": (2, False, False),
            "p1_b": (2, False, False),
            "p2_a": (2, False, False),
            "p2_b": (0, False, False),
        },
    )
    fe_report = evaluate_blind_bundle(
        bundle,
        fe_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(
            RankingStrategy("filtered_tier1", False),
            RankingStrategy("judge_drop_skip", True, apply_queue_threshold=True),
        ),
        now=REF_TIME,
    )
    assert "NEW_FALSE_EXCLUSIONS" in fe_report.decisions[0].candidate_rejections["judge_drop_skip"]
    assert fe_report.decisions[0].decision == "keep_filtered_tier1"

    # Case 5: ensure manual_review_count and missed_mandatory_violations are reported cleanly.
    def review_judge(self: object, vac: Vacancy, slot: ResumeSlot, profile: CandidateProfile) -> JudgeReport:
        base_rep = fake_judge(self, vac, slot, profile)
        if vac.vacancy_id == "v1b":
            return replace(base_rep, deterministic_score=None, bucket=FitBucket.REVIEW)
        return base_rep

    monkeypatch.setattr("hh_agent.application.mirror_judge.MirrorHHJudge.evaluate", review_judge)
    mv_labels = _label_map(
        bundle,
        {
            "p1_a": (2, True, False),
            "p1_b": (1, False, True),
            "p2_a": (2, False, False),
            "p2_b": (0, False, False),
        },
    )
    mv_report = evaluate_blind_bundle(
        bundle,
        mv_labels,
        LocalHeuristicLLMProvider,
        policy,
        strategies=(RankingStrategy("filtered_tier1", False), RankingStrategy("judge", True)),
        now=REF_TIME,
    )
    p1_metrics = next(m for m in mv_report.profile_metrics if m.profile_id == "prof_1" and m.strategy == "judge")
    assert p1_metrics.manual_review_count == 1
    assert p1_metrics.manual_review_rate == 0.5
    assert p1_metrics.missed_mandatory_violations == 1


def test_blind_eval_cli_end_to_end_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    resume = "Python-разработчик\nОпыт работы 5 лет\n- Разрабатывал сервисы на Python и PostgreSQL."
    bundle_data = {
        "bundle_id": "cli_roundtrip",
        "data_origin": "synthetic_fixture",
        "profiles": {"p_one": resume, "p_two": resume},
        "pairs": [
            {
                "pair_id": "pair_1",
                "profession": "python",
                "profile_id": "p_one",
                "vacancy": {
                    "vacancy_id": "cv1",
                    "employer_id": "e1",
                    "employer_name": "Учебная компания",
                    "title": "Python-разработчик",
                    "area": "Москва",
                    "work_format": "remote",
                    "key_skills": ["Python", "PostgreSQL"],
                    "description": "Нужны Python и PostgreSQL.",
                    "salary": {"from_amount": 250000, "to_amount": 320000, "currency": "RUR", "gross": False},
                },
            },
            {
                "pair_id": "pair_2",
                "profession": "python",
                "profile_id": "p_two",
                "vacancy": {
                    "vacancy_id": "cv2",
                    "employer_id": "e2",
                    "employer_name": "Учебная компания",
                    "title": "Python-разработчик",
                    "area": "Москва",
                    "work_format": "remote",
                    "key_skills": ["Python"],
                    "description": "Нужны Python и PostgreSQL.",
                    "salary": {"from_amount": 240000, "to_amount": 300000, "currency": "RUR", "gross": False},
                },
            },
        ],
    }
    bundle_path = tmp_path / "bundle.json"
    sheet_a_path = tmp_path / "sheet_a.json"
    sheet_b_path = tmp_path / "sheet_b.json"
    adj_path = tmp_path / "adj.json"
    reconciled_path = tmp_path / "reconciled.json"
    report_path = tmp_path / "report.json"
    bundle_path.write_text(json.dumps(bundle_data, ensure_ascii=False), encoding="utf-8")

    assert main(["blind-eval", "export", "--bundle", str(bundle_path), "--reviewer", "rev_a", "--out", str(sheet_a_path)]) == 0
    assert main(["blind-eval", "export", "--bundle", str(bundle_path), "--reviewer", "rev_b", "--out", str(sheet_b_path)]) == 0
    capsys.readouterr()

    sheet_a = json.loads(sheet_a_path.read_text(encoding="utf-8"))
    sheet_b = json.loads(sheet_b_path.read_text(encoding="utf-8"))
    for row in sheet_a["labels"]:
        row["relevance"] = 2
        row["mandatory_violation"] = False
        row["has_unknown_gap"] = False
    for row in sheet_b["labels"]:
        row["relevance"] = 1 if row["pair_id"] == "pair_2" else 2
        row["mandatory_violation"] = False
        row["has_unknown_gap"] = False
    sheet_a_path.write_text(json.dumps(sheet_a, ensure_ascii=False), encoding="utf-8")
    sheet_b_path.write_text(json.dumps(sheet_b, ensure_ascii=False), encoding="utf-8")
    adj_path.write_text(
        json.dumps(
            {
                "pair_2": {
                    "relevance": 2,
                    "mandatory_violation": False,
                    "has_unknown_gap": False,
                    "note": "согласовано арбитром",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert (
        main(
            [
                "blind-eval",
                "reconcile",
                "--bundle",
                str(bundle_path),
                "--sheet-a",
                str(sheet_a_path),
                "--sheet-b",
                str(sheet_b_path),
                "--adjudications",
                str(adj_path),
                "--out",
                str(reconciled_path),
            ]
        )
        == 0
    )
    capsys.readouterr()
    reconciled_json = json.loads(reconciled_path.read_text(encoding="utf-8"))
    assert reconciled_json["agreement"]["disagreement_pair_ids"] == ["pair_2"]
    assert reconciled_json["reconciled"]["pair_2"]["status"] == "adjudicated"

    assert (
        main(
            [
                "blind-eval",
                "evaluate",
                "--bundle",
                str(bundle_path),
                "--labels",
                str(reconciled_path),
                "--k",
                "5",
                "--min-profiles",
                "2",
                "--out",
                str(report_path),
            ]
        )
        == 0
    )
    out_json = json.loads(capsys.readouterr().out)
    assert out_json == json.loads(report_path.read_text(encoding="utf-8"))
    assert out_json["reveal_receipt"]["dataset_sha256"] == sheet_a["dataset_sha256"]
    assert out_json["decisions"][0]["profession"] == "python"
    assert out_json["decisions"][0]["decision"] == "keep_filtered_tier1"

    # Simulate a vacancy being closed after reviewers have submitted their labels.
    bundle_data["pairs"][0]["vacancy"]["archived"] = True
    bundle_path.write_text(json.dumps(bundle_data), encoding="utf-8")
    previous = report_path.read_bytes()
    assert main(["blind-eval", "evaluate", "--bundle", str(bundle_path), "--labels", str(reconciled_path),
                 "--out", str(report_path)]) == 1
    assert "DATASET_SHA256_MISMATCH" in capsys.readouterr().err
    assert report_path.read_bytes() == previous


def test_review_packet_masks_contacts_in_free_text_and_rejects_changed_context() -> None:
    profile = _profile()
    contact = "hr.recruit@example.org"
    claim = replace(profile.evidence_facts[0], exact_claim=f"Проект {profile.full_name} {profile.email}")
    slot = replace(profile.resume_slots[0], title=f"Python {profile.telegram}")
    profile = replace(profile, evidence_facts=(claim,), resume_slots=(slot,))
    vacancy = replace(_vacancy("job", description=f"Python {contact} {profile.phone}"),
                      key_skills=("SQL", "@review_contact"), response_url="https://example.org/private")
    pair = BlindEvalPair("pair", "python", "dev", profile, vacancy)
    bundle = BlindBundle("trial", "synthetic", (pair,))
    packet = export_blind_packet(bundle, "reader")
    raw = json.dumps(packet, ensure_ascii=False)
    for value in (profile.email, profile.phone, profile.telegram, profile.full_name, contact,
                  "@review_contact", "https://example.org/private"):
        assert value not in raw
    row = packet["labels"][0]
    assert row["vacancy"]["external_form"] is True and "Python" in raw
    row.update(relevance=2, mandatory_violation=False, has_unknown_gap=False)
    assert reviewer_sheet_from_dict(packet, bundle=bundle).labels[0].relevance == 2
    row["vacancy"]["description"] = "Другая роль"
    with pytest.raises(ValueError, match="REVIEW_CONTEXT_MISMATCH"):
        reviewer_sheet_from_dict(packet, bundle=bundle)
    with pytest.raises(ValueError, match="USE_PSEUDONYMOUS_CODES"):
        export_blind_packet(bundle, profile.email)


def test_blind_identity_covers_eligibility_intent_and_profile_evidence() -> None:
    pair = BlindEvalPair("pair", "python", "dev", _profile(), _vacancy("job"))
    bundle = BlindBundle("trial", "synthetic", (pair,))
    expected = compute_bundle_sha256(bundle)
    for fields in ({"archived": True}, {"has_test": True}, {"response_url": "https://example.org"},
                   {"professional_role": "QA"}, {"reviewed_requirement": "Go"},
                   {"published_at": REF_TIME.replace(year=2025)}):
        changed = replace(pair, vacancy=replace(pair.vacancy, **fields))
        assert compute_bundle_sha256(replace(bundle, pairs=(changed,))) != expected
    for fields in ({"salary_floor_mode": "no_floor"}, {"work_format_slice": "office"},
                   {"relocation_mode": "relocation_ready"},
                   {"profile": replace(pair.profile, education="Другое образование")}):
        assert compute_bundle_sha256(replace(bundle, pairs=(replace(pair, **fields),))) != expected


@pytest.mark.parametrize("field,value", [
    ("reviewer_a_mandatory_violation", "false"), ("reviewer_b_has_unknown_gap", 0),
    ("reviewer_a_relevance", "2"), ("reviewer_b_relevance", 3), ("relevance", True),
    ("relevance", 1), ("mandatory_violation", "false"), ("status", "adjudicated"),
    ("pair_id", "other"), ("reviewer_a_relevance", 1),
])
def test_inconsistent_reconciled_rows_are_not_coerced(field: str, value: object) -> None:
    bundle = BlindBundle("trial", "synthetic", (BlindEvalPair("pair", "python", "dev", _profile(), _vacancy("j")),))
    rows = reconciled_labels_to_dict(_label_map(bundle, {"pair": (2, False, False)}))
    rows["pair"][field] = value
    with pytest.raises(ValueError):
        reconciled_labels_from_dict(rows)


def test_two_resume_versions_are_one_participant_and_protocol_records_policy() -> None:
    pair = BlindEvalPair("a", "python", "v1", _profile(), _vacancy("first"), canonical_profile_id="candidate_1")
    other = replace(pair, pair_id="b", profile_id="v2", vacancy=_vacancy("second"))
    bundle = BlindBundle("trial", "synthetic", (pair, other))
    labels = _label_map(bundle, {"a": (2, False, False), "b": (2, False, False)})
    policy = ApplicationPolicy(min_tier1_score=0)
    result = evaluate_blind_bundle(bundle, labels, LocalHeuristicLLMProvider, policy, now=REF_TIME)
    assert result.decisions[0].reasons == ("INSUFFICIENT_PROFILES",)
    assert all(m.profile_id == "candidate_1" and m.total_pairs == 2 for m in result.profile_metrics)
    for changed, now in ((replace(policy, blacklisted_employers=("emp_first",)), REF_TIME),
                         (policy, REF_TIME.replace(day=27))):
        alt = evaluate_blind_bundle(bundle, labels, LocalHeuristicLLMProvider, changed, now=now)
        assert result.reveal_receipt["protocol_sha256"] != alt.reveal_receipt["protocol_sha256"]
    with pytest.raises(ValueError, match="INCONSISTENT_CANONICAL_PROFILE"):
        validate_blind_bundle(replace(bundle, pairs=(pair, replace(other, profile_id="v1", canonical_profile_id="new"))))


def test_pilot_example_rejects_string_flags_and_unbound_labels(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    example = Path(__file__).resolve().parents[1] / "examples/blind-eval/bundle.json"
    src = json.loads(example.read_text(encoding="utf-8"))
    src["pairs"][0]["vacancy"].pop("published_at")
    bundle = tmp_path / "example.json"
    bundle.write_text(json.dumps(src), encoding="utf-8")
    out = tmp_path / "review.json"
    cmd = ["blind-eval", "export", "--bundle", str(bundle), "--reviewer", "one", "--out", str(out)]
    assert main(cmd) == 0
    original = out.read_bytes()
    assert main(cmd) == 0 and out.read_bytes() == original
    sheet = json.loads(original)
    assert len(sheet["labels"]) == 2
    unbound = tmp_path / "unbound.json"
    unbound.write_text('{"reconciled":{}}', encoding="utf-8")
    assert main(["blind-eval", "evaluate", "--bundle", str(bundle), "--labels", str(unbound)]) == 1
    assert "DATASET_SHA256_MISMATCH" in capsys.readouterr().err
    src["pairs"][0]["vacancy"]["archived"] = "false"
    bundle.write_text(json.dumps(src), encoding="utf-8")
    assert main(cmd) == 1
    assert "INVALID_BLIND_VACANCY_FLAG" in capsys.readouterr().err
    assert out.read_bytes() == original
