"""Экспорт в LaTeX, DOCX и JSON Resume, предпросмотр текста после маскировки контактов."""

from __future__ import annotations

import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from hh_agent.domain.errors import DraftChangedError
from hh_agent.domain.models import ApplicationRecord, CandidateProfile, Vacancy

from .draft_review import approval_revision, review_draft
from .market_intelligence import select_contact_scope
from .pii import ANONYMIZATION_DISCLAIMER, PIIRedactor
from .resume_adapter import AdaptedResumePackage, ZeroFabricationResumeAdapter, compute_keyword_gap_diff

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


_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NUM_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)?")


def extract_docx_plain_text(docx_bytes: bytes) -> str:
    """Безопасно извлекает плоский текст из одноколоночного `.docx` в порядке чтения ATS."""
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("В архиве .docx отсутствует word/document.xml")
        raw_xml = zf.read("word/document.xml").decode("utf-8")
    if "<!DOCTYPE" in raw_xml.upper() or "<!ENTITY" in raw_xml.upper():
        raise ValueError("Отклонён небезопасный XML с DTD/ENTITY")
    root = ET.fromstring(raw_xml)
    lines: list[str] = []
    for para in root.iter(f"{_WORD_NS}p"):
        chunks = [node.text for node in para.iter(f"{_WORD_NS}t") if node.text]
        line = "".join(chunks).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def verify_ats_roundtrip(
    pkg: AdaptedResumePackage,
    profile: CandidateProfile,
    *,
    contact_channels: Sequence[str] | None = None,
    docx_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Круговая проверка читаемости `.docx` и `.html` глазами корпоративных ATS-экстракторов (задача E2)."""
    raw_docx = (
        docx_bytes
        if docx_bytes is not None
        else export_adapted_resume_docx(pkg, profile, contact_channels=contact_channels)
    )
    with zipfile.ZipFile(io.BytesIO(raw_docx), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    xml_root = ET.fromstring(doc_xml)

    has_tables = any(True for _ in xml_root.iter(f"{_WORD_NS}tbl"))
    multi_col = False
    for cols_el in xml_root.iter(f"{_WORD_NS}cols"):
        num_attr = cols_el.attrib.get(f"{_WORD_NS}num") or cols_el.attrib.get("num") or "1"
        if num_attr.isdigit() and int(num_attr) > 1:
            multi_col = True
    single_column_no_tables = not has_tables and not multi_col

    extracted_text = extract_docx_plain_text(raw_docx)
    cyrillic_preserved = bool(re.search(r"[А-Яа-яЁё]", extracted_text)) or not bool(
        re.search(r"[А-Яа-яЁё]", pkg.target_title + " ".join(b["exact_claim"] for b in pkg.tailored_bullets))
    )

    # Проверка 100% сохранности и порядка чтения всех фактов `tailored_bullets`
    missing_claims: list[str] = []
    last_pos = -1
    reading_order_preserved = True
    for bullet in pkg.tailored_bullets:
        claim = bullet["exact_claim"]
        pos = extracted_text.find(claim)
        if pos < 0:
            missing_claims.append(bullet["fact_id"])
            reading_order_preserved = False
        else:
            if pos < last_pos:
                reading_order_preserved = False
            last_pos = pos
    facts_roundtrip_ok = len(missing_claims) == 0

    # Проверка контактов: разрешённые присутствуют, скрытые НЕ утекли в шапку `.docx`
    scoped = select_contact_scope(profile, contact_channels)
    raw_channel_values = {
        "email": profile.email.strip(),
        "phone": profile.phone.strip(),
        "telegram": profile.telegram.strip(),
    }
    leaked_channels: list[str] = []
    header_lines = "\n".join(extracted_text.splitlines()[:4])
    for ch_name in scoped["omitted_channels"]:
        val = raw_channel_values.get(ch_name, "")
        if val and val in header_lines:
            leaked_channels.append(ch_name)
    contact_scope_enforced = len(leaked_channels) == 0

    # Numerical Whitelisting: ни одно число в буллетах не появилось «из воздуха»
    allowed_numbers: set[str] = {
        m.group(0).replace(",", ".")
        for f in profile.evidence_facts
        for m in _NUM_TOKEN_RE.finditer(f"{f.exact_claim} {f.personal_role}")
    }
    if profile.total_years_experience:
        allowed_numbers.add(f"{profile.total_years_experience:g}")
    ungrounded_numbers: list[str] = []
    for bullet in pkg.tailored_bullets:
        for m in _NUM_TOKEN_RE.finditer(bullet["exact_claim"]):
            norm_num = m.group(0).replace(",", ".")
            if norm_num not in allowed_numbers:
                ungrounded_numbers.append(norm_num)
    zero_ungrounded_numbers = len(ungrounded_numbers) == 0

    long_bullets = sum(1 for b in pkg.tailored_bullets if len(b["exact_claim"]) > 260)
    estimated_lines = max(1, sum(max(1, (len(line) + 79) // 80) for line in extracted_text.splitlines()))
    estimated_pages = max(1, (estimated_lines + 44) // 45)

    passed = (
        single_column_no_tables
        and cyrillic_preserved
        and facts_roundtrip_ok
        and reading_order_preserved
        and contact_scope_enforced
        and zero_ungrounded_numbers
    )
    return {
        "passed": passed,
        "single_column_no_tables": single_column_no_tables,
        "cyrillic_preserved": cyrillic_preserved,
        "facts_roundtrip_100pct": facts_roundtrip_ok,
        "reading_order_preserved": reading_order_preserved,
        "missing_fact_ids": missing_claims,
        "contact_scope_enforced": contact_scope_enforced,
        "leaked_contact_channels": leaked_channels,
        "zero_ungrounded_numbers": zero_ungrounded_numbers,
        "ungrounded_numbers": ungrounded_numbers,
        "estimated_pages": estimated_pages,
        "long_bullets_over_260_chars": long_bullets,
        "extracted_chars": len(extracted_text),
    }


def build_application_submission_bundle(
    record: ApplicationRecord,
    vacancy: Vacancy,
    profile: CandidateProfile,
    *,
    contact_channels: Sequence[str] | None = None,
    now: datetime | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Собирает синхронизированный пакет отклика (DOCX + HTML + JSON Resume + письмо + manifest.json)."""
    rev = review_draft(record, profile)
    if rev.get("status") != "ready" or not record.cover_letter or not record.resume_id:
        raise DraftChangedError(
            f"Нельзя собрать пакет отклика: требуется актуальный проверенный черновик (status={rev.get('status')})"
        )
    slot = profile.get_slot(record.resume_id)
    pkg = ZeroFabricationResumeAdapter().adapt(
        vacancy, profile, slot=slot, now=now, contact_channels=contact_channels,
    )
    gap_diff = compute_keyword_gap_diff(vacancy, profile, slot=slot, now=now)
    scoped = select_contact_scope(profile, contact_channels)

    docx_bytes = export_adapted_resume_docx(pkg, profile, contact_channels=contact_channels)
    html_bytes = pkg.single_column_html.encode("utf-8")
    jr_bytes = (
        json.dumps(
            export_adapted_resume_json_resume(pkg, profile, contact_channels=contact_channels),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    letter_bytes = (record.cover_letter.rstrip() + "\n").encode("utf-8")

    letter_fact_ids = [str(item["fact_id"]) for item in rev.get("evidence", [])]
    resume_fact_ids = [str(b["fact_id"]) for b in pkg.tailored_bullets]
    files: list[tuple[str, bytes]] = [
        ("resume.docx", docx_bytes),
        ("resume.html", html_bytes),
        ("resume.json", jr_bytes),
        ("cover_letter.txt", letter_bytes),
    ]
    manifest: dict[str, Any] = {
        "format": "hh-agent-submission-bundle-v1",
        "vacancy_id": vacancy.vacancy_id,
        "resume_id": record.resume_id,
        "state": record.state.value,
        "review_revision": rev["revision"],
        "approval_revision": approval_revision(record),
        "truth_grounded": pkg.truth_grounded,
        "letter_fact_ids": letter_fact_ids,
        "resume_fact_ids": resume_fact_ids,
        "shared_fact_ids": sorted(set(letter_fact_ids) & set(resume_fact_ids)),
        "all_letter_facts_in_resume": set(letter_fact_ids).issubset(set(resume_fact_ids)),
        "contact_scope": {
            "shared_channels": scoped["shared_channels"],
            "omitted_channels": scoped["omitted_channels"],
        },
        "keyword_gap_diff": gap_diff,
        "files": {
            name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            for name, data in files
        },
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in [("bundle_manifest.json", manifest_bytes), *files]:
            info = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buf.getvalue(), manifest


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
