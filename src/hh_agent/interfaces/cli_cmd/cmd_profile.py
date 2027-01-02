"""Подкоманды профиля, резюме, резервных копий, фидов и post-application."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
from pathlib import Path

from hh_agent import __version__
from hh_agent.application.ats_templates import (
    build_application_submission_bundle,
    export_adapted_resume_docx,
    export_adapted_resume_json_resume,
    export_adapted_resume_latex,
    verify_ats_roundtrip,
)
from hh_agent.application.fact_coach import audit_fact_ledger_star_car
from hh_agent.application.followup import FollowupCadence
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.ghost_jobs import detect_repost
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.monetization import verify_commercial_entitlement
from hh_agent.application.offer_stage import ContractCompanion, SalaryGapAnalyzer, generate_negotiation_draft
from hh_agent.application.profile_comparison import compare_profiles
from hh_agent.application.profile_merge import merge_candidate_profiles
from hh_agent.application.reply_watch import ReplyClassifier
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from hh_agent.application.story_bank import StoryBank
from hh_agent.domain.errors import ConfigValidationError
from hh_agent.domain.models import ApplicationRecord, ApplicationState, parse_iso_dt, utc_now
from hh_agent.infrastructure.backup import (
    export_workspace_backup,
    restore_workspace_backup,
    verify_workspace_backup,
)
from hh_agent.infrastructure.career_page_import import import_career_feed
from hh_agent.infrastructure.credentials_import import import_credentials_to_profile
from hh_agent.infrastructure.hh_api_adapter import FixtureVacancySource
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_policy, vacancy_from_dict
from hh_agent.infrastructure.runtime_config import (
    bootstrap_workspace,
    file_revision,
    import_resume_to_profile,
    list_profile_snapshots,
    load_runtime_settings,
    rollback_profile_snapshot,
    save_profile_json,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.safety import NotaryViolation, verify_application_package

from .common import LOCAL_PROFILE_PATH


def _cmd_check_profile(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    ref_now = parse_iso_dt(args.now) if args.now else None
    scheduler = ResumeFreshnessScheduler()
    auditor = UnifiedProfileAuditor(scheduler)
    findings = auditor.audit(profile, now=ref_now)

    print(f"=== Аудит Единого профиля: {profile.full_name} ({profile.candidate_id}) ===")
    print(f"Госуслуги: {'подтверждено' if profile.gosuslugi_verified else 'нет'}")
    print("\nСвежесть и расписание поднятий (4 ч / окно 42 дня):")
    for slot in profile.resume_slots:
        age = scheduler.age_days(slot, now=ref_now)
        nxt = scheduler.next_bump_time(slot, now=ref_now).isoformat()
        vis = "всем работодателям" if slot.visible_to_all else "ограничена"
        print(f"- {slot.resume_id} ({slot.title}): возраст={age:.1f} дн., видимость={vis}, след. поднятие={nxt}")

    print(f"\nНайдено замечаний: {len(findings)}")
    for f in findings:
        print(f"- [{f.severity.upper()}] {f.code} ({f.target_id}): {f.message}\n  Совет: {f.recommendation}")
    return 0

def _cmd_adapt_resume(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    scope_list = args.contact_scope.split(",") if args.contact_scope is not None else None
    pkg = ZeroFabricationResumeAdapter().adapt(target, profile, now=ref_now, contact_channels=scope_list)
    gap_diff = compute_keyword_gap_diff(target, profile, now=ref_now)
    if args.out_html:
        out = Path(args.out_html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(pkg.single_column_html, encoding="utf-8")
    if args.out_tex:
        out_tex = Path(args.out_tex)
        out_tex.parent.mkdir(parents=True, exist_ok=True)
        out_tex.write_text(
            export_adapted_resume_latex(pkg, profile, contact_channels=scope_list),
            encoding="utf-8",
        )
    if args.out_json_resume:
        out_jr = Path(args.out_json_resume)
        out_jr.parent.mkdir(parents=True, exist_ok=True)
        out_jr.write_text(
            json.dumps(
                export_adapted_resume_json_resume(pkg, profile, contact_channels=scope_list),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if args.out_docx:
        out_docx = Path(args.out_docx)
        out_docx.parent.mkdir(parents=True, exist_ok=True)
        out_docx.write_bytes(export_adapted_resume_docx(pkg, profile, contact_channels=scope_list))
    print(json.dumps(
        {
            "vacancy_id": pkg.vacancy_id,
            "base_resume_id": pkg.base_resume_id,
            "evidence": [
                {key: b[key] for key in ("fact_id", "matched_skills", "verification_status")}
                for b in pkg.tailored_bullets
            ],
            "target_title": pkg.target_title,
            "truth_grounded": pkg.truth_grounded,
            "ungrounded_rejected": list(pkg.ungrounded_rejected),
            "prioritized_skills": list(pkg.prioritized_skills),
            "keyword_gap_diff": gap_diff,
            "ats_score": {
                "total_score_10": pkg.ats_score.total_score_10,
                "keyword_coverage_10": pkg.ats_score.keyword_coverage_10,
                "metrics_xyz_10": pkg.ats_score.metrics_xyz_10,
                "action_verbs_10": pkg.ats_score.action_verbs_10,
                "ats_structure_10": pkg.ats_score.ats_structure_10,
                "human_naturalness_10": pkg.ats_score.human_naturalness_10,
                "matched_keywords": list(pkg.ats_score.matched_keywords),
                "missing_keywords": list(pkg.ats_score.missing_keywords),
                "warnings": list(pkg.ats_score.warnings),
            },
            "out_html": str(Path(args.out_html).resolve()) if args.out_html else None,
            "out_tex": str(Path(args.out_tex).resolve()) if args.out_tex else None,
            "out_json_resume": str(Path(args.out_json_resume).resolve()) if args.out_json_resume else None,
            "out_docx": str(Path(args.out_docx).resolve()) if args.out_docx else None,
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0

def _cmd_profile_snapshots(args: argparse.Namespace) -> int:
    print(json.dumps({"snapshots": list_profile_snapshots(args.profile)}, ensure_ascii=False, indent=2))
    return 0

def _cmd_rollback_profile(args: argparse.Namespace) -> int:
    result = rollback_profile_snapshot(args.profile, args.snapshot_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

def _cmd_backup(args: argparse.Namespace) -> int:
    if args.profile is not None and not Path(args.profile).is_file():
        raise FileNotFoundError("Указанный профиль для резервной копии не найден")
    result = export_workspace_backup(args.db, args.out, profile_path=args.profile or LOCAL_PROFILE_PATH)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

def _cmd_verify_backup(args: argparse.Namespace) -> int:
    print(json.dumps(verify_workspace_backup(args.file), indent=2))
    return 0

def _cmd_restore(args: argparse.Namespace) -> int:
    result = restore_workspace_backup(args.file, args.db, profile_path=args.profile)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

def _cmd_export_bundle(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    scope_list = args.contact_scope.split(",") if args.contact_scope is not None else None
    with SQLiteStateRepository(args.db) as repo:
        vac = repo.get_vacancy(args.vacancy_id)
        rec = repo.get_application(args.vacancy_id)
    if vac is None or rec is None:
        print(f"Карточка отклика {args.vacancy_id} не найдена в {args.db}", file=sys.stderr)
        return 1
    zip_bytes, manifest = build_application_submission_bundle(
        rec, vac, profile, contact_channels=scope_list,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(zip_bytes)
    print(json.dumps({"out_zip": str(out.resolve()), "manifest": manifest}, ensure_ascii=False, indent=2))
    return 0

def _cmd_readiness(args: argparse.Namespace) -> int:
    """Единая Go/No-Go проверка готовности локального контура к запуску (Zero-PII JSON)."""
    policy = load_policy(args.policy)
    settings = load_runtime_settings(args.policy)
    profile = load_candidate_profile(args.profile)
    findings = UnifiedProfileAuditor().audit(profile)
    blockers: list[str] = []
    if not profile.resume_slots:
        blockers.append("PROFILE_HAS_NO_SLOTS")
    if not policy.pause_on_test or not policy.pause_on_external_url:
        blockers.append("SAFETY_PAUSES_DISABLED")
    if policy.enable_real_apply and policy.auto_apply_enabled:
        blockers.append("DUAL_GUARD_AUTO_APPLY_ARMED")

    db_status: dict[str, object] = {"exists": False}
    if args.db and Path(args.db).is_file():
        with SQLiteStateRepository(args.db) as repo:
            chain_ok, chain_cnt, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_hex, tree_size = repo.get_audit_merkle_root()
        db_status = {
            "exists": True,
            "audit_chain_ok": chain_ok,
            "audit_events": chain_cnt if chain_ok else None,
            "state_event_consistency_ok": cons_ok,
            "mismatches": mismatches,
            "merkle_root_sha256": merkle_hex,
            "merkle_tree_size": tree_size,
        }
        if not chain_ok:
            blockers.append("AUDIT_CHAIN_CORRUPTED")
        if not cons_ok:
            blockers.append("STATE_EVENT_SPLIT_BRAIN")

    # Быстрая самопроверка инварианта нотариуса OFF == ON (даже при severity="error", advisory=True)
    probe = NotaryViolation(
        code="READINESS_ADVISORY",
        severity="error",
        target_id="self_check",
        message="advisory probe",
        suggested_relaxation="",
        advisory=True,
    )
    verdict_off = verify_application_package([], policy, advisory_notes=())
    verdict_on = verify_application_package([], policy, advisory_notes=(probe,))
    notary_ok = verdict_off.outcome == verdict_on.outcome and verdict_off.passed == verdict_on.passed
    if not notary_ok:
        blockers.append("NOTARY_OFF_EQUALS_ON_VIOLATED")

    payload = {
        "version": __version__,
        "ready": not blockers,
        "blockers": blockers,
        "policy": {
            "mode": policy.mode.value,
            "enable_real_apply": policy.enable_real_apply,
            "auto_apply_enabled": policy.auto_apply_enabled,
            "pause_on_test": policy.pause_on_test,
            "pause_on_external_url": policy.pause_on_external_url,
            "ru_cloud_only": policy.ru_cloud_only,
        },
        "profile": {
            "slots_count": len(profile.resume_slots),
            "facts_count": len(profile.evidence_facts),
            "snapshots_count": len(list_profile_snapshots(args.profile)),
            "audit_findings": len(findings),
            "audit_codes": [f.code for f in findings],
        },
        "llm_configured": settings.llm_explicitly_configured,
        "llm_model": settings.llm_model,
        "notary_off_equals_on": notary_ok,
        "db": db_status,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not blockers else 1

def _cmd_hh_twin(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    vacancies = FixtureVacancySource(args.vacancies).fetch_vacancies()
    ref_now = parse_iso_dt(args.now) if args.now else None
    target = next((v for v in vacancies if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        print(f"Вакансия {args.vacancy_id} не найдена", file=sys.stderr)
        return 1
    slot = profile.get_slot(args.resume_id) if args.resume_id else None
    report = HH8ReaderDigitalTwin().evaluate(target, profile, slot=slot, now=ref_now)
    payload = dataclasses.asdict(report)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0

def _cmd_init(args: argparse.Namespace) -> int:
    result = bootstrap_workspace(Path.cwd(), force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

def _cmd_import_resume(args: argparse.Namespace) -> int:
    source = Path(args.file)
    out = Path(args.out)
    if args.compare_with:
        first = import_resume_to_profile(args.compare_with, candidate_id=args.candidate_id)
        proposed = import_resume_to_profile(source, candidate_id=args.candidate_id)
        print(json.dumps(compare_profiles(first, proposed), ensure_ascii=False, indent=2))
        return 0
    if source.resolve() == out.resolve() or (out.exists() and source.samefile(out)):
        raise ValueError("Укажите отдельный файл для профиля. Исходное резюме должно сохраниться.")
    before = file_revision(out)
    original = file_revision(source)
    profile = import_resume_to_profile(source, candidate_id=args.candidate_id)
    if file_revision(source) != original:
        raise ValueError("Резюме изменилось во время чтения. Повторите сравнение.")
    inputs = json.dumps(
        [before, original, args.candidate_id, str(source.resolve()), source.suffix.lower(), str(out.resolve())],
        ensure_ascii=False,
    )
    revision = hashlib.sha256(inputs.encode("utf-8")).hexdigest()[:24]
    if args.preview:
        try:
            current = load_candidate_profile(out) if before is not None else None
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ValueError("В --out уже есть файл другого формата. Укажите новый путь для профиля.") from exc
        if file_revision(out) != before:
            raise ValueError("Профиль изменился. Повторите сравнение.")
        preview = {"comparison": compare_profiles(current, profile), "revision": revision}
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0
    if (before is not None or args.confirm is not None) and args.confirm != revision:
        raise ValueError("Для замены профиля выполните --preview, затем укажите --confirm со значением revision.")
    save_profile_json(profile, out, expected_revision=before)
    print(
        json.dumps(
            {
                "saved_to": str(out.resolve()),
                "candidate_id": profile.candidate_id,
                "title": profile.resume_slots[0].title,
                "skills_count": len(profile.resume_slots[0].key_skills),
                "facts_count": len(profile.evidence_facts),
                "truth_grounded_source": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

def _cmd_merge_resumes(args: argparse.Namespace) -> int:
    out = Path(args.out)
    sources = [Path(p) for p in args.files]
    if not args.include_current and len(sources) < 2:
        raise ValueError("Передайте минимум два файла в --files либо добавьте --include-current.")
    for src in sources:
        if src.resolve() == out.resolve() or (out.exists() and src.samefile(out)):
            raise ValueError("Целевой файл --out не должен совпадать ни с одним из исходных резюме.")

    before = file_revision(out)
    current = load_candidate_profile(out) if before is not None else None
    source_revs = [file_revision(src) for src in sources]
    if any(r is None for r in source_revs):
        raise ValueError("Один из файлов резюме не найден.")

    imported = [import_resume_to_profile(src, candidate_id=args.candidate_id) for src in sources]
    if [file_revision(src) for src in sources] != source_revs or file_revision(out) != before:
        raise ValueError("Входные файлы изменились во время чтения. Повторите сравнение.")

    to_merge = ([current, *imported] if (args.include_current and current is not None) else imported)
    merge_res = merge_candidate_profiles(to_merge, candidate_id=args.candidate_id)
    inputs = json.dumps(
        [
            before,
            source_revs,
            bool(args.include_current),
            args.candidate_id,
            [str(s.resolve()) for s in sources],
            str(out.resolve()),
        ],
        ensure_ascii=False,
    )
    revision = hashlib.sha256(inputs.encode("utf-8")).hexdigest()[:24]
    if args.preview:
        payload = {
            "merge_summary": merge_res.summary_dict(),
            "comparison": compare_profiles(current, merge_res.merged_profile),
            "revision": revision,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if (before is not None or args.confirm is not None) and args.confirm != revision:
        raise ValueError("Для сохранения объединённого профиля выполните --preview, затем --confirm REVISION.")
    save_profile_json(merge_res.merged_profile, out, expected_revision=before)
    print(
        json.dumps(
            {
                "saved_to": str(out.resolve()),
                "merge_summary": merge_res.summary_dict(),
                "truth_grounded_source": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

def _cmd_coach_facts(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    target = None
    if args.vacancy_id:
        from hh_agent.infrastructure.loaders import load_vacancies

        vacs = load_vacancies(args.vacancies)
        target = next((v for v in vacs if v.vacancy_id == args.vacancy_id), None)
        if target is None:
            raise ValueError(f"Вакансия не найдена: {args.vacancy_id}")
    report = audit_fact_ledger_star_car(profile, target)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0

def _cmd_verify_ats(args: argparse.Namespace) -> int:
    from hh_agent.infrastructure.loaders import load_vacancies

    profile = load_candidate_profile(args.profile)
    vacs = load_vacancies(args.vacancies)
    target = next((v for v in vacs if v.vacancy_id == args.vacancy_id), None)
    if target is None:
        raise ValueError(f"Вакансия не найдена: {args.vacancy_id}")
    ref_now = parse_iso_dt(args.now) if args.now else None
    channels = [c.strip() for c in args.contact_scope.split(",") if c.strip()] if args.contact_scope is not None else None
    pkg = ZeroFabricationResumeAdapter().adapt(
        target,
        profile,
        contact_channels=channels,
        now=ref_now,
    )
    audit = verify_ats_roundtrip(pkg, profile, contact_channels=channels)
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 0

def _cmd_story_bank(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    bank = StoryBank()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            records = repo.list_applications()
        bank.extract_from_applications(records, profile, require_verified=not args.allow_self_declared)
    elif profile.evidence_facts and args.story_action == "list":
        for fact in profile.evidence_facts:
            if not args.allow_self_declared and fact.verification_status.value == "self_declared":
                continue
            bank.add_story(profile, (fact.fact_id,), require_verified=not args.allow_self_declared)

    if args.story_action == "list":
        print(json.dumps({"stories": [s.to_dict() for s in bank.stories], "draft_only": True}, ensure_ascii=False, indent=2))
        return 0
    if args.story_action == "add":
        fids = [x.strip() for x in (args.fact_ids or "").split(",") if x.strip()]
        story = bank.add_story(
            profile,
            fids,
            reflection=str(args.reflection or ""),
            require_verified=not args.allow_self_declared,
        )
        print(json.dumps({"story": story.to_dict(), "draft_only": True}, ensure_ascii=False, indent=2))
        return 0
    question = str(args.question or "").strip()
    if not question:
        raise ValueError("Укажите вопрос для адаптации истории")
    if args.fact_ids:
        fids = [x.strip() for x in args.fact_ids.split(",") if x.strip()]
        story = bank.add_story(profile, fids, require_verified=not args.allow_self_declared)
    else:
        if not bank.stories and profile.evidence_facts:
            bank.add_story(profile, (profile.evidence_facts[0].fact_id,), require_verified=not args.allow_self_declared)
        picked = bank.select_stories_for_question(question, n=1)
        if not picked:
            raise ValueError("NO_ELIGIBLE_STORIES")
        story = picked[0]
    print(json.dumps(bank.adapt_story(story, question, profile), ensure_ascii=False, indent=2))
    return 0

def _cmd_followup(args: argparse.Namespace) -> int:
    profile = load_candidate_profile(args.profile)
    ref_now = parse_iso_dt(args.now) if args.now else utc_now()
    with SQLiteStateRepository(args.db) as repo:
        rec = repo.get_application(args.vacancy_id)
    if rec is None:
        raise KeyError(f"Отклик не найден: {args.vacancy_id}")
    cadence = FollowupCadence()
    actions = cadence.compute_followup_schedule(rec, now=ref_now, stage_override=args.stage_override)
    if args.followup_action == "schedule":
        print(
            json.dumps(
                {
                    "vacancy_id": rec.vacancy_id,
                    "state": rec.state.value,
                    "actions": [a.to_dict() for a in actions],
                    "draft_only": True,
                    "auto_send": False,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if not actions:
        raise ValueError("NO_FOLLOWUP_ACTION_AVAILABLE")
    bank = StoryBank()
    bank.extract_from_applications((rec,), profile, require_verified=False)
    print(json.dumps(cadence.generate_followup_draft(rec, actions[0], profile, story_bank=bank), ensure_ascii=False, indent=2))
    return 0

def _cmd_reply(args: argparse.Namespace) -> int:
    clf = ReplyClassifier()
    classification = clf.classify_reply(args.text, days_since_last_contact=args.days_silent)
    suggestion = None
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            rec = repo.get_application(args.vacancy_id)
        if rec is not None:
            suggestion = clf.suggest_tracker_update(rec, classification).to_dict()
    if suggestion is None:
        ephemeral = ApplicationRecord(vacancy_id=args.vacancy_id, employer_id="emp_cli", state=ApplicationState.SUBMITTED)
        suggestion = clf.suggest_tracker_update(ephemeral, classification).to_dict()
    print(
        json.dumps(
            {
                "classification": classification.to_dict(),
                "suggestion": suggestion,
                "auto_applied": False,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

def _cmd_ghost_jobs(args: argparse.Namespace) -> int:
    ref_now = parse_iso_dt(args.now) if args.now else utc_now()
    if args.db and Path(args.db).exists():
        with SQLiteStateRepository(args.db) as repo:
            vacs = repo.list_vacancies(limit=500)
    else:
        vacs = [vacancy_from_dict(v) for v in load_json(args.vacancies)]
    reports = [
        detect_repost(vac, vacs, now=ref_now).to_dict()
        for vac in vacs
    ]
    flagged = [r for r in reports if r["advisory_flags"]]
    print(
        json.dumps(
            {
                "scanned": len(reports),
                "flagged": len(flagged),
                "advisory_only": True,
                "reports": reports,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0

def _cmd_offer(args: argparse.Namespace) -> int:
    if args.offer_action == "read":
        text = Path(args.file).read_text(encoding="utf-8")
        companion = ContractCompanion()
        clauses = companion.read_contract(text)
        pack = companion.generate_lawyer_questions(clauses)
        print(json.dumps({"clauses": [c.to_dict() for c in clauses], **pack}, ensure_ascii=False, indent=2))
        return 0
    report = SalaryGapAnalyzer().analyze(
        desired=args.desired,
        advertised=args.advertised,
        offered=args.offered,
        currency=args.currency,
        gross=bool(args.gross),
        same_market=not bool(args.different_market),
        competing_offer=args.competing,
    )
    clauses = []
    if args.contract_file:
        clauses = ContractCompanion().read_contract(Path(args.contract_file).read_text(encoding="utf-8"))
    draft = generate_negotiation_draft(report, clauses)
    print(json.dumps({"gap": report.to_dict(), "negotiation_draft": draft}, ensure_ascii=False, indent=2))
    return 0

def _cmd_import_career_feed(args: argparse.Namespace) -> int:
    out_inbox = Path(args.out_inbox_dir) if args.out_inbox_dir else None
    ref_now = parse_iso_dt(args.now) if args.now else None
    if args.db:
        with SQLiteStateRepository(args.db) as repo:
            report = import_career_feed(
                Path(args.input),
                repository=repo,
                out_inbox_dir=out_inbox,
                max_age_days=args.max_age_days,
                now=ref_now,
            )
    else:
        report = import_career_feed(
            Path(args.input),
            out_inbox_dir=out_inbox,
            max_age_days=args.max_age_days,
            now=ref_now,
        )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0

def _cmd_import_credentials(args: argparse.Namespace) -> int:
    source = Path(args.input)
    target = Path(args.profile)
    before = file_revision(target)
    if before is None:
        raise ConfigValidationError(f"Профиль не найден: {target}")
    src_rev = file_revision(source)
    if src_rev is None:
        raise ConfigValidationError(f"Файл сертификатов не найден: {source}")
    profile = load_candidate_profile(target)
    ref_now = parse_iso_dt(args.now) if args.now else None
    updated, report = import_credentials_to_profile(
        profile,
        source,
        upgrade_matching_facts=bool(args.upgrade_matching_facts),
        now=ref_now,
    )
    if file_revision(source) != src_rev or file_revision(target) != before:
        raise ValueError("Профиль или файл сертификатов изменился во время чтения. Повторите --preview.")
    revision = hashlib.sha256(
        json.dumps(
            {
                "before": before,
                "source": src_rev,
                "upgrade_matching_facts": bool(args.upgrade_matching_facts),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    payload: dict[str, object] = {
        "preview": bool(args.preview),
        "revision": revision,
        "report": report.to_dict(),
    }
    if args.preview:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.confirm != revision:
        raise ValueError("Для сохранения подтверждений в профиль выполните --preview, затем укажите --confirm REVISION.")
    save_profile_json(updated, target, expected_revision=before)
    payload["saved"] = True
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0

def _cmd_verify_entitlement(args: argparse.Namespace) -> int:
    ent_path = Path(args.file)
    if not ent_path.is_file():
        raise ConfigValidationError(f"Файл лицензии не найден: {ent_path}")
    raw_bytes = ent_path.read_bytes()
    if not raw_bytes or len(raw_bytes) > 65_536 or b"\x00" in raw_bytes:
        raise ValueError("Файл лицензии пуст, содержит NUL-байты или превышает 64 КиБ")
    token = json.loads(raw_bytes.decode("utf-8"))
    ref_now = parse_iso_dt(args.now) if args.now else None
    result = verify_commercial_entitlement(
        token,
        trusted_public_keys_hex=(args.public_key_hex,),
        now=ref_now,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.valid else 2
