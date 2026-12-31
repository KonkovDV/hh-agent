"""Локальный Zero-Fabrication импортёр подтверждений навыков и сертификатов (ЭТК/Госуслуги/hh.ru/W3C VC).

Принципы:
- Никаких сетевых вызовов: читаются только локальные обычные файлы (без symlinks/junctions, <= 8 МиБ).
- Все внешние псевдонимы источников (`gosuslugi_etk`, `hh_certified`, `hh_skill`, `gosuslugi_skill`, `github`)
  нормализуются к каноническому `VerificationLevel` без дублирования enum.
- `self_declared` и неизвестные источники отклоняются fail-closed.
- W3C VC 2.0 `eddsa-jcs-2022` проверяются криптографически через `verify_vc_eddsa_jcs_2022()`
  строго против `TrustedIssuerRegistry`; локальные выгрузки честно помечаются `cryptographically_verified=False`.
"""

from __future__ import annotations

import csv
import io
import json
import stat
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from hh_agent.domain.models import (
    CandidateProfile,
    EvidenceFact,
    VerificationLevel,
    VerifiedSkill,
    utc_now,
)
from hh_agent.safety.vc_eddsa_jcs import TrustedIssuerRegistry, verify_vc_eddsa_jcs_2022

_MAX_CREDENTIALS_BYTES: Final[int] = 8 * 1024 * 1024

_SOURCE_ALIASES: Final[dict[str, VerificationLevel]] = {
    "etk": VerificationLevel.ETK_VERIFIED,
    "etk_verified": VerificationLevel.ETK_VERIFIED,
    "gosuslugi_etk": VerificationLevel.ETK_VERIFIED,
    "этк": VerificationLevel.ETK_VERIFIED,
    "трудовая": VerificationLevel.ETK_VERIFIED,
    "gosuslugi": VerificationLevel.GOSUSLUGI_SKILL,
    "gosuslugi_skill": VerificationLevel.GOSUSLUGI_SKILL,
    "госуслуги": VerificationLevel.GOSUSLUGI_SKILL,
    "hh": VerificationLevel.HH_TEST,
    "hh_test": VerificationLevel.HH_TEST,
    "hh_skill": VerificationLevel.HH_TEST,
    "hh_certified": VerificationLevel.HH_TEST,
    "github": VerificationLevel.GITHUB_PUBLIC,
    "github_public": VerificationLevel.GITHUB_PUBLIC,
}

_LEVEL_RANK: Final[dict[VerificationLevel, int]] = {
    VerificationLevel.SELF_DECLARED: 0,
    VerificationLevel.GITHUB_PUBLIC: 1,
    VerificationLevel.HH_TEST: 2,
    VerificationLevel.GOSUSLUGI_SKILL: 3,
    VerificationLevel.ETK_VERIFIED: 4,
}


def resolve_credential_level(raw_source: str | None) -> VerificationLevel:
    """Нормализует источник сертификата к каноническому `VerificationLevel` (fail-closed для `self_declared`)."""
    norm = (raw_source or "").strip().casefold().replace("-", "_").replace(" ", "_")
    if not norm or norm == VerificationLevel.SELF_DECLARED.value:
        raise ValueError("CREDENTIAL_SOURCE_SELF_DECLARED_FORBIDDEN")
    level = _SOURCE_ALIASES.get(norm)
    if level is None:
        raise ValueError(f"UNSUPPORTED_CREDENTIAL_SOURCE:{norm}")
    return level


@dataclass(frozen=True)
class CredentialImportReport:
    """Zero-PII отчёт локального импорта подтверждений (без путей и сырых ПДн)."""

    source_format: str
    as_of: str
    total_records: int
    imported_records: int
    cryptographically_verified_count: int
    local_declared_count: int
    added_skills: tuple[str, ...]
    upgraded_skills: tuple[str, ...]
    unchanged_skills: tuple[str, ...]
    facts_upgraded_count: int
    gosuslugi_verified: bool
    rejected_count: int
    rejected_reasons: tuple[str, ...]
    honesty_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_format": self.source_format,
            "as_of": self.as_of,
            "total_records": self.total_records,
            "imported_records": self.imported_records,
            "cryptographically_verified_count": self.cryptographically_verified_count,
            "local_declared_count": self.local_declared_count,
            "added_skills": list(self.added_skills),
            "upgraded_skills": list(self.upgraded_skills),
            "unchanged_skills": list(self.unchanged_skills),
            "facts_upgraded_count": self.facts_upgraded_count,
            "gosuslugi_verified": self.gosuslugi_verified,
            "rejected_count": self.rejected_count,
            "rejected_reasons": list(self.rejected_reasons),
            "honesty_note": self.honesty_note,
        }


def _read_regular_file(path: Path) -> str:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Символические ссылки и junction запрещены")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Ожидается обычный файл сертификатов")
    if info.st_size <= 0 or info.st_size > _MAX_CREDENTIALS_BYTES:
        raise ValueError(f"Размер файла должен быть в диапазоне 1..{_MAX_CREDENTIALS_BYTES} байт")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_CREDENTIALS_BYTES + 1)
    if len(raw) > _MAX_CREDENTIALS_BYTES or b"\x00" in raw:
        raise ValueError("Некорректный или слишком большой файл сертификатов")
    return raw.decode("utf-8-sig")


def _load_credential_records(path: Path) -> tuple[str, list[dict[str, Any]]]:
    text = _read_regular_file(path)
    ext = path.suffix.lower()
    if ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise ValueError("Пустой CSV-файл сертификатов")
        return "credentials_csv", [dict(row) for row in reader]
    if ext == ".json":
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return "credentials_json", [r for r in parsed if isinstance(r, dict)]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("credentials"), list):
                return "credentials_json", [r for r in parsed["credentials"] if isinstance(r, dict)]
            if isinstance(parsed.get("verifiableCredentials"), list):
                return "credentials_json", [r for r in parsed["verifiableCredentials"] if isinstance(r, dict)]
            return "credentials_json", [parsed]
        raise ValueError("Некорректный корневой формат JSON сертификатов")
    raise ValueError("Поддерживаются только локальные .json и .csv файлы сертификатов")


def _extract_skills_list(value: Any) -> list[str]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [str(x).strip() for x in value if str(x).strip()]
    if isinstance(value, str) and value.strip():
        sep = "|" if "|" in value else ","
        return [part.strip() for part in value.split(sep) if part.strip()]
    return []


def _is_w3c_vc_record(record: Mapping[str, Any]) -> bool:
    proof = record.get("proof")
    if isinstance(proof, Mapping) and str(proof.get("cryptosuite", "")).strip() == "eddsa-jcs-2022":
        return True
    return isinstance(record.get("credentialSubject"), Mapping) and "issuer" in record


def import_credentials_to_profile(
    profile: CandidateProfile,
    input_path: Path,
    *,
    trusted_issuers: TrustedIssuerRegistry | None = None,
    revoked_ids: Collection[str] = (),
    upgrade_matching_facts: bool = False,
    now: datetime | None = None,
) -> tuple[CandidateProfile, CredentialImportReport]:
    """Импортирует локальные подтверждения (ЭТК/Госуслуги/hh.ru/W3C VC) в профиль без сетевых запросов."""
    ref_now = now or utc_now()
    source_format, records = _load_credential_records(Path(input_path))

    existing_by_key: dict[str, VerifiedSkill] = {
        vs.skill.strip().casefold(): vs for vs in profile.verified_skills if vs.skill.strip()
    }
    original_ranks: dict[str, int] = {
        k: _LEVEL_RANK.get(vs.source, 0) for k, vs in existing_by_key.items()
    }

    imported_records = 0
    crypto_verified = 0
    local_declared = 0
    rejected_reasons: list[str] = []
    fact_upgrades_by_id: dict[str, VerificationLevel] = {}
    verified_skill_levels: dict[str, VerificationLevel] = {}
    gosuslugi_hit = profile.gosuslugi_verified

    for record in records:
        if _is_w3c_vc_record(record):
            if trusted_issuers is None:
                rejected_reasons.append("TRUSTED_ISSUER_REGISTRY_REQUIRED")
                continue
            vc_res = verify_vc_eddsa_jcs_2022(
                record,
                trusted_issuers=trusted_issuers,
                revoked_ids=revoked_ids,
                now=ref_now,
            )
            if not vc_res.valid:
                rejected_reasons.append(vc_res.reason_code)
                continue
            try:
                level = resolve_credential_level(vc_res.verification_level)
            except ValueError as exc:
                rejected_reasons.append(str(exc))
                continue
            skills = [s.strip() for s in vc_res.verified_skills if s.strip()]
            if not skills:
                rejected_reasons.append("EMPTY_CREDENTIAL_SKILLS")
                continue
            imported_records += 1
            crypto_verified += 1
            subject_raw = record.get("credentialSubject")
            fact_id = str(subject_raw.get("fact_id") or "").strip() if isinstance(subject_raw, Mapping) else ""
        else:
            raw_source = str(
                record.get("source")
                or record.get("verification_level")
                or record.get("issuer_type")
                or ""
            ).strip()
            try:
                level = resolve_credential_level(raw_source)
            except ValueError as exc:
                rejected_reasons.append(str(exc))
                continue
            skills = _extract_skills_list(record.get("skills") or record.get("skill"))
            if not skills:
                rejected_reasons.append("EMPTY_CREDENTIAL_SKILLS")
                continue
            imported_records += 1
            local_declared += 1
            fact_id = str(record.get("fact_id") or "").strip()

        if level in {VerificationLevel.ETK_VERIFIED, VerificationLevel.GOSUSLUGI_SKILL}:
            gosuslugi_hit = True
        if fact_id:
            prev_fl = fact_upgrades_by_id.get(fact_id)
            if prev_fl is None or _LEVEL_RANK[level] > _LEVEL_RANK[prev_fl]:
                fact_upgrades_by_id[fact_id] = level

        for skill_name in skills:
            key = skill_name.casefold()
            prev_vs = existing_by_key.get(key)
            if prev_vs is None or _LEVEL_RANK[level] > _LEVEL_RANK[prev_vs.source]:
                existing_by_key[key] = VerifiedSkill(skill=prev_vs.skill if prev_vs else skill_name, source=level)
            prev_sl = verified_skill_levels.get(key)
            if prev_sl is None or _LEVEL_RANK[level] > _LEVEL_RANK[prev_sl]:
                verified_skill_levels[key] = level

    added_skills: list[str] = []
    upgraded_skills: list[str] = []
    unchanged_skills: list[str] = []
    for key, vs in sorted(existing_by_key.items()):
        if key not in original_ranks:
            added_skills.append(vs.skill)
        elif _LEVEL_RANK[vs.source] > original_ranks[key]:
            upgraded_skills.append(vs.skill)
        elif key in verified_skill_levels:
            unchanged_skills.append(vs.skill)

    updated_facts: list[EvidenceFact] = []
    facts_upgraded = 0
    for fact in profile.evidence_facts:
        target_level = fact.verification_status
        if upgrade_matching_facts:
            explicit = fact_upgrades_by_id.get(fact.fact_id)
            if explicit is not None and _LEVEL_RANK[explicit] > _LEVEL_RANK[target_level]:
                target_level = explicit
            for sk in fact.skills:
                cand_lvl = verified_skill_levels.get(sk.strip().casefold())
                if cand_lvl is not None and _LEVEL_RANK[cand_lvl] > _LEVEL_RANK[target_level]:
                    target_level = cand_lvl
        if target_level is not fact.verification_status:
            facts_upgraded += 1
            updated_facts.append(replace(fact, verification_status=target_level))
        else:
            updated_facts.append(fact)

    updated_profile = replace(
        profile,
        gosuslugi_verified=gosuslugi_hit,
        verified_skills=tuple(sorted(existing_by_key.values(), key=lambda x: (x.skill.casefold(), x.source.value))),
        evidence_facts=tuple(updated_facts),
    )

    if crypto_verified > 0 and local_declared == 0:
        note = "Все импортированные аттестации проверены криптографически по W3C VC 2.0 eddsa-jcs-2022."
    elif crypto_verified > 0:
        note = (
            "Часть записей проверена по W3C VC 2.0 eddsa-jcs-2022; остальные импортированы как локальные "
            "метки источника без сетевой проверки издателя."
        )
    else:
        note = (
            "Локальный импорт меток источника без сетевого обращения к Госуслугам или hh.ru "
            "(cryptographically_verified=false)."
        )

    report = CredentialImportReport(
        source_format=source_format,
        as_of=ref_now.isoformat(),
        total_records=len(records),
        imported_records=imported_records,
        cryptographically_verified_count=crypto_verified,
        local_declared_count=local_declared,
        added_skills=tuple(added_skills),
        upgraded_skills=tuple(upgraded_skills),
        unchanged_skills=tuple(unchanged_skills),
        facts_upgraded_count=facts_upgraded,
        gosuslugi_verified=gosuslugi_hit,
        rejected_count=len(rejected_reasons),
        rejected_reasons=tuple(rejected_reasons),
        honesty_note=note,
    )
    return updated_profile, report
