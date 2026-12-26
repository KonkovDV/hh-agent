"""ATS-экспорт Zero-Fabrication (LaTeX `.tex`, JSON Resume v1) и предпросмотр `model_text` (152-ФЗ).

Переносит лучшие идеи из `srbhr/Resume-Matcher` (чистый одноколоночный LaTeX/структурированный
экспорт под конкретную вакансию) и `KonkovDV/fsp-talent` (показ точного очищенного текста
`model_text`, который уходит во внешнюю LLM, и выборочное раскрытие контактов `select_contact_scope`).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from hh_agent.domain.models import CandidateProfile

from .market_intelligence import select_contact_scope
from .pii import ANONYMIZATION_DISCLAIMER, PIIRedactor
from .resume_adapter import AdaptedResumePackage

_LATEX_MAP: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def escape_latex(text: str) -> str:
    """Экранирует спецсимволы LaTeX для безопасной сборки одноколоночного резюме."""
    return "".join(_LATEX_MAP.get(ch, ch) for ch in text)


def export_adapted_resume_latex(
    pkg: AdaptedResumePackage,
    profile: CandidateProfile,
    *,
    contact_channels: Sequence[str] | None = None,
) -> str:
    """Генерирует одноколоночный ATS-безопасный `.tex` строго из `AdaptedResumePackage`."""
    scoped = select_contact_scope(profile, contact_channels)
    contact_parts = [
        escape_latex(val)
        for val in scoped["contacts"].values()
        if isinstance(val, str) and val
    ]
    if profile.city.strip():
        contact_parts.insert(0, escape_latex(profile.city.strip()))
    contact_line = r" $\cdot$ ".join(contact_parts)

    skills_line = escape_latex(", ".join(pkg.prioritized_skills))
    summary_items = "\n".join(rf"  \item {escape_latex(line)}" for line in pkg.summary_lines)
    bullet_items = "\n".join(
        rf"  \item \textbf{{{escape_latex(b.get('company', ''))} ({escape_latex(b.get('role', ''))}):}} "
        rf"{escape_latex(b.get('claim', ''))}"
        for b in pkg.tailored_bullets
    )

    return "\n".join(
        [
            r"\documentclass[10pt,a4paper]{article}",
            r"\usepackage[utf8]{inputenc}",
            r"\usepackage[T2A]{fontenc}",
            r"\usepackage[russian,english]{babel}",
            r"\usepackage[margin=1.6cm]{geometry}",
            r"\usepackage{enumitem}",
            r"\setlength{\parindent}{0pt}",
            r"\begin{document}",
            rf"\section*{{{escape_latex(profile.full_name or 'Кандидат')}}}",
            rf"\textbf{{{escape_latex(pkg.target_title)}}}\\",
            contact_line,
            r"\subsection*{Резюме}",
            r"\begin{itemize}[leftmargin=*,nosep]",
            summary_items or r"  \item Опыт подтверждён локальным профилем.",
            r"\end{itemize}",
            r"\subsection*{Ключевые навыки}",
            skills_line or "—",
            r"\subsection*{Подтверждённый опыт}",
            r"\begin{itemize}[leftmargin=*,nosep]",
            bullet_items or r"  \item См. приложенные EvidenceFact.",
            r"\end{itemize}",
            rf"% hh-agent zero-fabrication: vacancy={escape_latex(pkg.vacancy_id)} ats={pkg.ats_score.total_score_10:.2f}/10 grounded={pkg.truth_grounded}",
            r"\end{document}",
            "",
        ]
    )


def export_adapted_resume_json_resume(
    pkg: AdaptedResumePackage,
    profile: CandidateProfile,
    *,
    contact_channels: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Экспорт в стандартную схему `jsonresume.org` v1 строго без фабрикации фактов."""
    scoped = select_contact_scope(profile, contact_channels)
    contacts: dict[str, str | None] = scoped["contacts"]
    basics: dict[str, Any] = {
        "name": profile.full_name or "Кандидат",
        "label": pkg.target_title,
        "summary": " ".join(pkg.summary_lines),
        "location": {"city": profile.city},
    }
    if contacts.get("email"):
        basics["email"] = contacts["email"]
    if contacts.get("phone"):
        basics["phone"] = contacts["phone"]
    profiles: list[dict[str, str]] = []
    if contacts.get("telegram"):
        profiles.append({"network": "Telegram", "username": str(contacts["telegram"])})
    if contacts.get("github"):
        profiles.append({"network": "GitHub", "username": str(contacts["github"])})
    if profiles:
        basics["profiles"] = profiles

    grouped: dict[tuple[str, str], list[str]] = {}
    for b in pkg.tailored_bullets:
        key = (b.get("company", ""), b.get("role", ""))
        grouped.setdefault(key, []).append(b.get("claim", ""))
    work = [
        {"name": comp, "position": role, "highlights": claims}
        for (comp, role), claims in grouped.items()
    ]

    return {
        "$schema": "https://raw.githubusercontent.com/jsonresume/resume-schema/v1.0.0/schema.json",
        "basics": basics,
        "work": work,
        "skills": [{"name": sk} for sk in pkg.prioritized_skills],
        "meta": {
            "generator": "hh-agent",
            "vacancy_id": pkg.vacancy_id,
            "base_resume_id": pkg.base_resume_id,
            "truth_grounded": pkg.truth_grounded,
            "ats_score_10": pkg.ats_score.total_score_10,
            "shared_contact_channels": scoped["shared_channels"],
            "omitted_contact_channels": scoped["omitted_channels"],
        },
    }


def preview_llm_payload(
    text: str,
    profile: CandidateProfile | None = None,
) -> dict[str, Any]:
    """Показывает точный очищенный `model_text`, который увидит внешняя LLM (152-ФЗ)."""
    names = [profile.full_name] if profile and profile.full_name else []
    extra = list(names)
    redactor = PIIRedactor(extra_names=extra)
    red = redactor.redact(text, known_names=names)
    # Дополнительно скрываем точные email/phone/telegram из профиля, если они записаны нестандартно.
    cleaned = red.text
    removed_mapping = dict(red.mapping)
    if profile is not None:
        for kind, raw_val in (
            ("EMAIL", profile.email.strip()),
            ("PHONE", profile.phone.strip()),
            ("TG", profile.telegram.strip()),
        ):
            if raw_val and raw_val in cleaned:
                token = f"[PII_{kind}_PROFILE]"
                cleaned = cleaned.replace(raw_val, token)
                removed_mapping[token] = raw_val
    return {
        "model_text": cleaned,
        "redacted_placeholders": sorted(removed_mapping.keys()),
        "pii_removed_count": len(removed_mapping),
        "original_chars": len(text),
        "redacted_chars": len(cleaned),
        "disclaimer": ANONYMIZATION_DISCLAIMER,
    }
