"""Утилиты загрузки конфигураций и фикстур в доменные модели (UTF-8)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from hh_agent.domain.errors import ConfigValidationError
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    ExecutionMode,
    ExperienceVariant,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
    VerifiedSkill,
    parse_iso_dt,
    utc_now,
)
from hh_agent.safety.prompt_guard import validate_safe_regex


def load_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


_KNOWN_POLICY_KEYS = frozenset(
    {
        "mode",
        "enable_real_apply",
        "auto_apply_enabled",
        "auto_min_score",
        "min_tier1_score",
        "strong_fit_threshold",
        "consider_threshold",
        "max_daily_applications",
        "max_hourly_applications",
        "batch_size",
        "work_window_start_hour",
        "work_window_end_hour",
        "employer_cooldown_days",
        "seen_applied_ttl_days",
        "seen_filtered_ttl_days",
        "min_salary_rub",
        "allowed_work_formats",
        "require_city_match_for_onsite",
        "blacklisted_employers",
        "exclude_regexes",
        "include_regexes",
        "require_hitl_approval",
        "pause_on_test",
        "pause_on_external_url",
        "cover_letter_min_chars",
        "cover_letter_max_chars",
        "max_jd_ngram_overlap",
        "dilution_penalty_weight",
        "breaker_failure_threshold",
        "breaker_reset_after_sec",
        "pacing_base_delay",
        "pacing_long_pause_chance",
        "pacing_long_pause",
        "pacing_micro_rest_every",
        "pacing_micro_rest",
        "pacing_rest_after_applies",
        "pacing_rest_seconds",
        "timezone_offset_hours",
        "ru_cloud_only",
        "allow_private_llm_url",
        "data_retention_days",
        "ghost_job_max_age_days",
        "enable_palermo_veto",
    }
)


def _flatten_toml_policy(data: dict[str, Any]) -> dict[str, Any]:
    """Разворачивает секционный TOML-конфиг в плоский словарь полей ApplicationPolicy."""
    flat: dict[str, Any] = {}
    app = data.get("app", {})
    limits = data.get("limits", {})
    auto = data.get("auto", {})
    filters = data.get("filters", {})
    cover = data.get("cover_letter", {})
    pacing = data.get("pacing", {})
    safety = data.get("safety", {})
    scoring = data.get("scoring", {})

    mapping: dict[str, Any] = {}
    for key in ("mode", "enable_real_apply", "auto_apply_enabled", "require_hitl_approval", "pause_on_test", "pause_on_external_url"):
        if key in app:
            mapping[key] = app[key]
    for key in ("max_daily_applications", "max_hourly_applications", "batch_size", "employer_cooldown_days", "seen_applied_ttl_days", "seen_filtered_ttl_days"):
        if key in limits:
            mapping[key] = limits[key]
    if "work_window" in limits:
        ww = limits["work_window"]
        if not isinstance(ww, list) or len(ww) != 2 or not all(type(h) is int for h in ww):
            raise ConfigValidationError("limits.work_window должен содержать два целых часа")
        mapping["work_window_start_hour"], mapping["work_window_end_hour"] = ww
    if "min_score" in auto:
        mapping["auto_min_score"] = auto["min_score"]
    if "min_tier1_score" in scoring:
        mapping["min_tier1_score"] = scoring["min_tier1_score"]
    if "strong_fit_threshold" in scoring:
        mapping["strong_fit_threshold"] = scoring["strong_fit_threshold"]
    if "consider_threshold" in scoring:
        mapping["consider_threshold"] = scoring["consider_threshold"]
    if "dilution_penalty_weight" in scoring:
        mapping["dilution_penalty_weight"] = scoring["dilution_penalty_weight"]
    for key in ("min_salary_rub", "allowed_work_formats", "require_city_match_for_onsite", "blacklisted_employers", "exclude_regexes", "include_regexes"):
        if key in filters:
            mapping[key] = filters[key]
    for key in ("cover_letter_min_chars", "cover_letter_max_chars", "max_jd_ngram_overlap"):
        if key in cover:
            mapping[key] = cover[key]
    for key in ("breaker_failure_threshold", "breaker_reset_after_sec", "enable_palermo_veto", "ru_cloud_only", "allow_private_llm_url", "data_retention_days", "ghost_job_max_age_days", "timezone_offset_hours"):
        if key in safety:
            mapping[key] = safety[key]
    for key in ("base_delay", "long_pause_chance", "long_pause", "micro_rest_every", "micro_rest", "rest_after_applies", "rest_seconds"):
        if key in pacing:
            mapping[f"pacing_{key}"] = pacing[key]

    allowed_sections = {"app", "limits", "auto", "filters", "cover_letter", "pacing", "safety", "scoring", "llm", "telegram", "hh", "resume"}
    for section in data:
        if section not in allowed_sections:
            raise ConfigValidationError(f"Неизвестная секция TOML: [{section}]")
    flat.update(mapping)
    return flat


def validate_policy(policy: ApplicationPolicy) -> None:
    if not policy.pause_on_test or not policy.pause_on_external_url:
        raise ConfigValidationError("Тесты и внешние ссылки требуют ручной проверки. Оба флага pause_on_* должны быть true")
    if not (1 <= policy.max_daily_applications <= 200):
        raise ConfigValidationError("max_daily_applications должен быть в диапазоне 1..200")
    if policy.max_hourly_applications < 1:
        raise ConfigValidationError("max_hourly_applications должен быть >= 1")
    if policy.batch_size < 1:
        raise ConfigValidationError("batch_size должен быть >= 1")
    if not (0 <= policy.work_window_start_hour < policy.work_window_end_hour <= 24):
        raise ConfigValidationError("work_window должен удовлетворять 0 <= start < end <= 24")
    if not (0.0 <= policy.auto_min_score <= 1.0):
        raise ConfigValidationError("auto_min_score должен быть в диапазоне 0.0..1.0")
    if not (0.0 <= policy.min_tier1_score <= 1.0):
        raise ConfigValidationError("min_tier1_score должен быть в диапазоне 0.0..1.0")
    if policy.cover_letter_max_chars > 5000:
        raise ConfigValidationError("cover_letter_max_chars не должен превышать 5000 (лимит hh.ru)")
    if policy.cover_letter_min_chars > policy.cover_letter_max_chars:
        raise ConfigValidationError("cover_letter_min_chars > cover_letter_max_chars")
    if policy.breaker_failure_threshold < 1:
        raise ConfigValidationError("breaker_failure_threshold должен быть >= 1")
    if not (0.0 <= policy.pacing_long_pause_chance <= 1.0):
        raise ConfigValidationError("pacing_long_pause_chance должен быть в диапазоне 0.0..1.0")
    for field_name in ("pacing_base_delay", "pacing_long_pause", "pacing_micro_rest", "pacing_rest_seconds"):
        lo, hi = getattr(policy, field_name)
        if not (0.0 < lo <= hi):
            raise ConfigValidationError(f"{field_name}: ожидается 0 < lo <= hi")
    for field_name in ("pacing_micro_rest_every", "pacing_rest_after_applies"):
        lo, hi = getattr(policy, field_name)
        if not (1 <= lo <= hi):
            raise ConfigValidationError(f"{field_name}: ожидается 1 <= lo <= hi")
    for pattern in (*policy.exclude_regexes, *policy.include_regexes):
        validate_safe_regex(pattern)
    if not (-12 <= policy.timezone_offset_hours <= 14):
        raise ConfigValidationError("timezone_offset_hours должен быть в диапазоне -12..14")
    if policy.data_retention_days < 0:
        raise ConfigValidationError("data_retention_days должен быть >= 0")


def load_policy(path: str | Path) -> ApplicationPolicy:
    p = Path(path)
    if p.suffix.lower() == ".toml":
        with p.open("rb") as fh:
            raw_toml = tomllib.load(fh)
        data = _flatten_toml_policy(raw_toml)
    else:
        data = load_json(p)

    if not isinstance(data, dict):
        raise ConfigValidationError("Политика должна быть объектом")
    unknown = set(data.keys()) - _KNOWN_POLICY_KEYS
    if unknown:
        raise ConfigValidationError(f"Неизвестные ключи политики: {', '.join(sorted(unknown))}")

    def _flag(key: str, default: bool) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise ConfigValidationError(f"{key} должен быть true или false без кавычек")
        return value

    def _pair_float(key: str, default: tuple[float, float]) -> tuple[float, float]:
        val = data.get(key, default)
        if len(val) != 2:
            raise ConfigValidationError(f"{key} должен содержать ровно 2 числа")
        return (float(val[0]), float(val[1]))

    def _pair_int(key: str, default: tuple[int, int]) -> tuple[int, int]:
        val = data.get(key, default)
        if len(val) != 2:
            raise ConfigValidationError(f"{key} должен содержать ровно 2 целых числа")
        return (int(val[0]), int(val[1]))

    policy = ApplicationPolicy(
        mode=ExecutionMode(data.get("mode", ExecutionMode.APPROVAL.value)),
        enable_real_apply=_flag("enable_real_apply", False),
        auto_apply_enabled=_flag("auto_apply_enabled", False),
        auto_min_score=float(data.get("auto_min_score", 0.85)),
        min_tier1_score=float(data.get("min_tier1_score", 0.35)),
        strong_fit_threshold=float(data.get("strong_fit_threshold", 0.75)),
        consider_threshold=float(data.get("consider_threshold", 0.55)),
        max_daily_applications=int(data.get("max_daily_applications", 25)),
        max_hourly_applications=int(data.get("max_hourly_applications", 5)),
        batch_size=int(data.get("batch_size", 12)),
        work_window_start_hour=int(data.get("work_window_start_hour", 9)),
        work_window_end_hour=int(data.get("work_window_end_hour", 21)),
        employer_cooldown_days=int(data.get("employer_cooldown_days", 14)),
        seen_applied_ttl_days=int(data.get("seen_applied_ttl_days", 30)),
        seen_filtered_ttl_days=int(data.get("seen_filtered_ttl_days", 7)),
        min_salary_rub=int(data.get("min_salary_rub", 160000)),
        allowed_work_formats=tuple(data.get("allowed_work_formats", ("remote", "hybrid", "office"))),
        require_city_match_for_onsite=_flag("require_city_match_for_onsite", True),
        blacklisted_employers=tuple(data.get("blacklisted_employers", ())),
        exclude_regexes=tuple(data.get("exclude_regexes", ())),
        include_regexes=tuple(data.get("include_regexes", ())),
        require_hitl_approval=_flag("require_hitl_approval", True),
        pause_on_test=_flag("pause_on_test", True),
        pause_on_external_url=_flag("pause_on_external_url", True),
        cover_letter_min_chars=int(data.get("cover_letter_min_chars", 250)),
        cover_letter_max_chars=int(data.get("cover_letter_max_chars", 1100)),
        max_jd_ngram_overlap=float(data.get("max_jd_ngram_overlap", 0.28)),
        dilution_penalty_weight=float(data.get("dilution_penalty_weight", 0.20)),
        breaker_failure_threshold=int(data.get("breaker_failure_threshold", 3)),
        breaker_reset_after_sec=float(data.get("breaker_reset_after_sec", 1800.0)),
        pacing_base_delay=_pair_float("pacing_base_delay", (3.5, 6.5)),
        pacing_long_pause_chance=float(data.get("pacing_long_pause_chance", 0.059)),
        pacing_long_pause=_pair_float("pacing_long_pause", (14.0, 36.0)),
        pacing_micro_rest_every=_pair_int("pacing_micro_rest_every", (25, 40)),
        pacing_micro_rest=_pair_float("pacing_micro_rest", (40.0, 100.0)),
        pacing_rest_after_applies=_pair_int("pacing_rest_after_applies", (10, 12)),
        pacing_rest_seconds=_pair_float("pacing_rest_seconds", (180.0, 300.0)),
        timezone_offset_hours=int(data.get("timezone_offset_hours", 3)),
        ru_cloud_only=_flag("ru_cloud_only", True),
        allow_private_llm_url=_flag("allow_private_llm_url", True),
        data_retention_days=int(data.get("data_retention_days", 14)),
        ghost_job_max_age_days=int(data.get("ghost_job_max_age_days", 30)),
        enable_palermo_veto=_flag("enable_palermo_veto", True),
    )
    validate_policy(policy)
    return policy


def load_candidate_profile(path: str | Path) -> CandidateProfile:
    return candidate_profile_from_dict(load_json(path))


def candidate_profile_from_dict(data: dict[str, Any]) -> CandidateProfile:
    verified = tuple(
        VerifiedSkill(
            skill=item["skill"],
            source=VerificationLevel(item.get("source", "self_declared")),
        )
        for item in data.get("verified_skills", [])
    )
    variants = tuple(
        ExperienceVariant(
            variant_id=item["variant_id"],
            company=item["company"],
            role_title=item["role_title"],
            version_label=item.get("version_label", "v1"),
            start_date=item["start_date"],
            end_date=item.get("end_date"),
            is_own_project=bool(item.get("is_own_project", False)),
        )
        for item in data.get("experience_variants", [])
    )
    slots = tuple(
        ResumeSlot(
            resume_id=item["resume_id"],
            title=item["title"],
            professional_role=item["professional_role"],
            visible_to_all=bool(item.get("visible_to_all", True)),
            experience_variant_ids=tuple(item.get("experience_variant_ids", [])),
            key_skills=tuple(item.get("key_skills", [])),
            work_format=item.get("work_format", "remote"),
            desired_salary_rub=item.get("desired_salary_rub"),
            updated_at=parse_iso_dt(item.get("updated_at")) or utc_now(),
        )
        for item in data.get("resume_slots", [])
    )
    facts = tuple(
        EvidenceFact(
            fact_id=item["fact_id"],
            experience_variant_id=item["experience_variant_id"],
            category=item["category"],
            exact_claim=item["exact_claim"],
            personal_role=item.get("personal_role", ""),
            skills=tuple(item.get("skills", [])),
            years_of_experience=float(item.get("years_of_experience", 0.0)),
            verification_status=VerificationLevel(item.get("verification_status", "self_declared")),
        )
        for item in data.get("evidence_facts", [])
    )
    return CandidateProfile(
        candidate_id=data["candidate_id"],
        full_name=data["full_name"],
        email=data["email"],
        phone=data["phone"],
        telegram=data.get("telegram", ""),
        city=data["city"],
        metro=data.get("metro", ""),
        education=data.get("education", ""),
        total_years_experience=float(data.get("total_years_experience", 0.0)),
        gosuslugi_verified=bool(data.get("gosuslugi_verified", False)),
        verified_skills=verified,
        experience_variants=variants,
        resume_slots=slots,
        evidence_facts=facts,
    )


def vacancy_from_dict(item: dict[str, Any]) -> Vacancy:
    salary_raw = item.get("salary")
    salary = None
    if isinstance(salary_raw, dict):
        lo = salary_raw.get("from_amount", salary_raw.get("from"))
        hi = salary_raw.get("to_amount", salary_raw.get("to"))
        fallback_amt = salary_raw.get("amount")
        if lo is None and hi is None and fallback_amt is not None:
            lo = fallback_amt
            hi = fallback_amt
        salary = SalaryRange(
            from_amount=lo,
            to_amount=hi,
            currency=salary_raw.get("currency", "RUR"),
            gross=bool(salary_raw.get("gross", False)),
        )
    return Vacancy(
        vacancy_id=str(item["vacancy_id"]),
        employer_id=str(item["employer_id"]),
        employer_name=str(item["employer_name"]),
        title=str(item["title"]),
        area=str(item.get("area", "")),
        work_format=str(item.get("work_format", "remote")),
        professional_role=str(item.get("professional_role", "")),
        key_skills=tuple(item.get("key_skills", [])),
        description=str(item.get("description", "")),
        published_at=parse_iso_dt(item.get("published_at")) or utc_now(),
        salary=salary,
        has_test=bool(item.get("has_test", False)),
        response_url=item.get("response_url"),
        response_letter_required=bool(item.get("response_letter_required", False)),
        archived=bool(item.get("archived", False)),
        employer_trusted=(
            bool(item["employer_trusted"]) if item.get("employer_trusted") is not None else None
        ),
        employer_accredited_it=(
            bool(item["employer_accredited_it"])
            if item.get("employer_accredited_it") is not None
            else None
        ),
    )


def load_vacancies(path: str | Path) -> list[Vacancy]:
    raw = load_json(path)
    return [vacancy_from_dict(item) for item in raw]
