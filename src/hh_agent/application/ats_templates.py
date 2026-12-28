"""Экспорт в LaTeX, DOCX и JSON Resume, предпросмотр текста после маскировки контактов."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Sequence
from typing import Any
from xml.sax.saxutils import escape as xml_escape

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
    items = []
    for bullet in pkg.tailored_bullets:
        heading = " — ".join(s for s in (bullet["role_title"], bullet["company"]) if s)
        prefix = rf"\textbf{{{escape_latex(heading)}}} — " if heading else ""
        items.append(rf"  \item {prefix}{escape_latex(bullet['exact_claim'])}")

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
            summary_items or r"  \item —",
            r"\end{itemize}",
            r"\subsection*{Ключевые навыки}",
            skills_line or "—",
            r"\subsection*{Опыт работы}",
            r"\begin{itemize}[leftmargin=*,nosep]",
            "\n".join(items) or r"  \item —",
            r"\end{itemize}",
            f"% grounded={pkg.truth_grounded}",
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
        key = (b["company"], b["role_title"])
        grouped.setdefault(key, []).append(b["exact_claim"])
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
            "vacancy_id": pkg.vacancy_id,
            "base_resume_id": pkg.base_resume_id,
            "truth_grounded": pkg.truth_grounded,
            "ats_score_10": pkg.ats_score.total_score_10,
            "shared_contact_channels": scoped["shared_channels"],
            "omitted_contact_channels": scoped["omitted_channels"],
        },
    }


def _clean_xml_text(text: str) -> str:
    """Удаляет недопустимые в XML 1.0 управляющие символы и экранирует разметку."""
    safe = "".join(ch for ch in text if ch in ("\t", "\n", "\r") or ord(ch) >= 0x20)
    return xml_escape(safe)


def _docx_paragraph(text: str, *, bold: bool = False, size_half_pt: int = 22) -> str:
    rpr = f"<w:rPr>{'<w:b/>' if bold else ''}<w:sz w:val=\"{size_half_pt}\"/></w:rPr>"
    return f"<w:p><w:r>{rpr}<w:t xml:space=\"preserve\">{_clean_xml_text(text)}</w:t></w:r></w:p>"


def export_adapted_resume_docx(
    pkg: AdaptedResumePackage,
    profile: CandidateProfile,
    *,
    contact_channels: Sequence[str] | None = None,
) -> bytes:
    """Генерирует одноколоночный ATS-безопасный `.docx` средствами stdlib строго без фабрикации."""
    scoped = select_contact_scope(profile, contact_channels)
    contact_parts = [
        val for val in scoped["contacts"].values() if isinstance(val, str) and val
    ]
    if profile.city.strip():
        contact_parts.insert(0, profile.city.strip())

    paragraphs: list[str] = [
        _docx_paragraph(profile.full_name or "Кандидат", bold=True, size_half_pt=32),
        _docx_paragraph(pkg.target_title, bold=True, size_half_pt=24),
    ]
    if contact_parts:
        paragraphs.append(_docx_paragraph(" · ".join(contact_parts), size_half_pt=20))

    paragraphs.append(_docx_paragraph("Резюме", bold=True, size_half_pt=24))
    for line in pkg.summary_lines or ("—",):
        paragraphs.append(_docx_paragraph(f"• {line}", size_half_pt=21))

    paragraphs.append(_docx_paragraph("Ключевые навыки", bold=True, size_half_pt=24))
    paragraphs.append(_docx_paragraph(", ".join(pkg.prioritized_skills) or "—", size_half_pt=21))

    paragraphs.append(_docx_paragraph("Опыт работы", bold=True, size_half_pt=24))
    if pkg.tailored_bullets:
        for bullet in pkg.tailored_bullets:
            heading = " — ".join(s for s in (bullet["role_title"], bullet["company"]) if s)
            prefix = f"{heading}: " if heading else ""
            paragraphs.append(_docx_paragraph(f"• {prefix}{bullet['exact_claim']}", size_half_pt=21))
    else:
        paragraphs.append(_docx_paragraph("• —", size_half_pt=21))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        + "".join(paragraphs)
        + "<w:sectPr/>"
        "</w:body>"
        "</w:document>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, xml_body in (
            ("[Content_Types].xml", content_types_xml),
            ("_rels/.rels", rels_xml),
            ("word/document.xml", document_xml),
        ):
            info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, xml_body.encode("utf-8"))
    return buf.getvalue()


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
