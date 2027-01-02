"""Тесты психометрики C1 (Gwet AC1, Krippendorff α, gate), парного вывода и TOST-абстенции."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hh_agent.application.blind_eval import (
    BlindBundle,
    BlindEvalPair,
    ReviewerLabel,
    ReviewerSheet,
    _evaluate_c1_agreement_gate,
    _gwet_ac1,
    _gwet_ac2,
    _krippendorff_alpha_interval,
    _krippendorff_alpha_ordinal,
    agreement_report_to_dict,
    blind_eval_report_to_dict,
    compute_bundle_sha256,
    evaluate_blind_bundle,
    reconcile_reviewer_sheets,
)
from hh_agent.application.sandbox_eval import (
    _paired_sign_flip_p_value,
    compute_paired_power_sample_size,
    compute_tost_equivalence,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.notifiers import ConsoleNotifier


def test_gwet_ac1_and_krippendorff_alpha_exact_values() -> None:
    # Совпадение 100%: AC1 = 1.0, α не определена (d_e = 0)
    assert _gwet_ac1([2, 2, 2, 2], [2, 2, 2, 2]) == 1.0
    assert _krippendorff_alpha_interval([2, 2, 2, 2], [2, 2, 2, 2]) is None

    # Пустые и несовпадающие по длине входы
    assert _gwet_ac1([], []) is None
    assert _krippendorff_alpha_interval([], []) is None
    assert _gwet_ac1([1], [1, 2]) is None

    # Неидеальное согласие (выборки [0, 1, 2, 2] vs [0, 2, 2, 2])
    assert _gwet_ac1([0, 1, 2, 2], [0, 2, 2, 2]) == pytest.approx(0.6596, abs=1e-4)
    assert _gwet_ac2([0, 1, 2, 2], [0, 2, 2, 2]) == pytest.approx(0.8667, abs=1e-4)
    assert _krippendorff_alpha_interval([0, 1, 2, 2], [0, 2, 2, 2]) == pytest.approx(0.8511, abs=1e-4)
    assert _krippendorff_alpha_ordinal([0, 1, 2, 2], [0, 2, 2, 2]) == pytest.approx(0.7500, abs=1e-4)

    # Порядковый AC2 отличает соседние ошибки (0<->1) от крайних (0<->2), в отличие от номинального AC1
    adj_a = [0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2]
    adj_b = [1, 0, 0, 0, 2, 1, 1, 1, 2, 2, 2, 2]
    ext_b = [2, 0, 0, 0, 1, 1, 1, 1, 0, 2, 2, 2]
    assert _gwet_ac2(adj_a, adj_b) > _gwet_ac2(adj_a, ext_b)  # type: ignore[operator]

    # Точный sign-flip при n <= 12 и точная t-мощность
    assert _paired_sign_flip_p_value([0.1, 0.2, 0.3, 0.4, 0.5]) == pytest.approx(2.0 / 32.0, abs=1e-4)
    pwr_t = compute_paired_power_sample_size(sigma=0.20, delta=0.10, alpha=0.05, power=0.80, paired_diff_sd=True)
    assert pwr_t.required_n == 32 and pwr_t.required_n_exact_t == 34

    # Полное расхождение бинарных меток -> отрицательная α Криппендорфа
    assert _krippendorff_alpha_interval([0, 2], [2, 0]) == pytest.approx(-0.5, abs=1e-4)


def test_c1_gate_detects_prevalence_paradox_and_adequacy() -> None:
    # 12 пар, 11 одинаковых "2", 1 пара (2, 1): высокая точность и AC1, но низкая κ
    status, reasons, adequacy = _evaluate_c1_agreement_gate(
        total_pairs=12,
        exact_agreement_rate=round(11 / 12, 4),
        cohen_kappa=0.0,
        quadratic_weighted_kappa=0.0,
        gwet_ac1=0.902,
    )
    assert status == "STRATIFIED_SAMPLING_REQUIRED"
    assert adequacy == "pilot_adequate"
    assert "LOW_OR_UNDEFINED_QUADRATIC_KAPPA" in reasons
    assert "PREVALENCE_PARADOX_SUSPECTED" in reasons

    status_full, reasons_full, adequacy_full = _evaluate_c1_agreement_gate(
        total_pairs=32,
        exact_agreement_rate=0.9,
        cohen_kappa=0.75,
        quadratic_weighted_kappa=0.82,
        gwet_ac1=0.88,
    )
    assert status_full == "READY_FOR_EVALUATION"
    assert reasons_full == ()
    assert adequacy_full == "full_c1_adequate"


def test_blind_eval_serializes_psychometrics_and_paired_inference() -> None:
    now = datetime(2027, 1, 2, tzinfo=UTC)
    pairs: list[BlindEvalPair] = []
    for p_idx in range(2):
        prof = CandidateProfile(
            candidate_id=f"c_{p_idx}",
            full_name=f"Кандидат {p_idx}",
            email=f"c{p_idx}@example.invalid",
            phone="+7 900 000-00-00",
            telegram=f"@cand_{p_idx}",
            city="Москва",
            metro="",
            education="Высшее",
            total_years_experience=4.0,
            gosuslugi_verified=False,
            verified_skills=(),
            experience_variants=(),
            resume_slots=(ResumeSlot(f"r_{p_idx}", "Python Developer", "Python", True, (f"ev_{p_idx}",), ("Python", "FastAPI", "Docker"), "remote", 220_000, now),),
            evidence_facts=(
                EvidenceFact(f"f_{p_idx}", f"ev_{p_idx}", "project", "Разрабатывал сервисы на Python и FastAPI", "Разработчик", skills=("Python", "FastAPI")),
            ),
        )
        for v_idx in range(3):
            pairs.append(
                BlindEvalPair(
                    pair_id=f"p{p_idx}_v{v_idx}",
                    profession="python",
                    profile_id=f"prof_{p_idx}",
                    profile=prof,
                    vacancy=Vacancy(
                        f"vac_{p_idx}_{v_idx}",
                        f"emp_{v_idx}",
                        "Синтетик",
                        "Python Developer",
                        "Москва",
                        "remote",
                        "Python Developer",
                        ("Python", "FastAPI"),
                        "Требуется Python, FastAPI и Docker.",
                        now,
                    ),
                )
            )
    bundle = BlindBundle(bundle_id="c1_psych", data_origin="synthetic", pairs=tuple(pairs))
    sha = compute_bundle_sha256(bundle)
    rels = [2, 1, 0, 2, 1, 0]
    sheet_a = ReviewerSheet("r1", sha, tuple(ReviewerLabel(p.pair_id, r, False, False) for p, r in zip(pairs, rels, strict=True)))
    sheet_b = ReviewerSheet("r2", sha, tuple(ReviewerLabel(p.pair_id, r, False, False) for p, r in zip(pairs, rels, strict=True)))
    agreement, reconciled = reconcile_reviewer_sheets(bundle, sheet_a, sheet_b)
    ag_dict = agreement_report_to_dict(agreement)
    assert ag_dict["c1_gate_status"] == "READY_FOR_EVALUATION"
    assert ag_dict["gwet_ac1"] == 1.0
    assert ag_dict["gwet_ac2"] == 1.0
    assert ag_dict["krippendorff_alpha_interval"] == 1.0
    assert ag_dict["krippendorff_alpha_ordinal"] == 1.0
    assert ag_dict["mandatory_violation_gwet_ac1"] == 1.0
    assert "gwet_ac2" in ag_dict["per_profession"]["python"]

    report = evaluate_blind_bundle(
        bundle,
        reconciled,
        LocalHeuristicLLMProvider,
        ApplicationPolicy(),
        now=now,
    )
    rep_dict = blind_eval_report_to_dict(report)
    dec = rep_dict["decisions"][0]
    assert dec["c1_diagnostic_verdict"] in {"ELIGIBLE_FOR_EMPIRICAL_COMPARISON", "PROFILE_EXTRACTION_BOTTLENECK"}
    assert dec["delta_ndcg_ci95"] is not None and len(dec["delta_ndcg_ci95"]) == 2
    assert dec["sign_flip_p_value"] is not None and 0.0 <= dec["sign_flip_p_value"] <= 1.0
    assert dec["min_achievable_p_value"] == pytest.approx(0.5, abs=1e-6)
    assert dec["underpowered_for_alpha_005"] is True
    assert dec["ci_low_sample_warning"] is True


def test_tost_distinguishes_zero_diff_abstention_from_real_variance() -> None:
    zero = compute_tost_equivalence([0.0, 0.0, 0.0], margin=0.02, alpha=0.05)
    assert zero.zero_variance is True
    assert zero.informative_judge_test is False
    assert zero.interpretation_code == "zero_variance_trivial_equivalence_check_abstention"

    const_shift = compute_tost_equivalence([0.01, 0.01, 0.01], margin=0.02, alpha=0.05)
    assert const_shift.zero_variance is True
    assert const_shift.informative_judge_test is True
    assert const_shift.interpretation_code == "zero_variance_constant_shift"

    varied = compute_tost_equivalence([-0.005, 0.002, 0.004, -0.001, 0.003], margin=0.02, alpha=0.05)
    assert varied.zero_variance is False
    assert varied.informative_judge_test is True
    assert varied.interpretation_code == "standard_tost"


def test_console_notifier_redacts_title_and_org_pii() -> None:
    vac = Vacancy(
        "v_pii",
        "emp_pii",
        "ООО Тест +7 (999) 123-45-67",
        "Python Developer tg @secret_recruiter",
        "Москва",
        "remote",
        "Python Developer",
        ("Python",),
        "Описание",
        datetime(2027, 1, 2, tzinfo=UTC),
    )
    rendered = ConsoleNotifier._format_card(vac, 0.85, "Текст письма")
    assert "999" not in rendered
    assert "@secret_recruiter" not in rendered
    assert "123-45-67" not in rendered
