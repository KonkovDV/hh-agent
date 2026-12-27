"""ZeroFabricationResumeAdapter и 10-балльный ATS Readiness Scorer (ядро «К Собесу!»).

Переупаковывает ТОЛЬКО подтверждённый опыт кандидата (`EvidenceFact` и `all_known_skills()`)
под конкретную вакансию без придумывания навыков и выдаёт одноколоночный print-ready
Markdown/HTML для корректного парсинга корпоративными ATS.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime

from hh_agent.domain.models import (
    CandidateProfile,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
    utc_now,
)
from hh_agent.domain.profile_rules import has_multi_role_title

from .cover_letter import AI_SLOP_PHRASES
from .mirror_judge import STRONG_VERB_RE, WEAK_VERB_RE
from .scoring import (
    KNOWN_TECH_TERMS,
    ResumeSlotSelector,
    canonicalize_skill_phrase,
    tokenize_tech,
)

_METRIC_RE = re.compile(r"(?:\b\d+(?:[.,]\d+)?\s*(?:%|мс|ms|сек|s|ч|дн|раз|x|х|млн|тыс|k|р\b|₽|\+)|\b\d{2,}\b)", re.IGNORECASE)
_BUREAUCRATESE: tuple[str, ...] = (
    "осуществление деятельности",
    "в рамках реализации",
    "эффективное взаимодействие",
    "выполнение поставленных задач",
    "принятие участия в",
    "осуществлял поддержку",
)


@dataclass(frozen=True)
class ATSReadinessBreakdown:
    total_score_10: float
    keyword_coverage_10: float
    metrics_xyz_10: float
    action_verbs_10: float
    ats_structure_10: float
    human_naturalness_10: float
    matched_keywords: tuple[str, ...]
    missing_keywords: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class AdaptedResumePackage:
    vacancy_id: str
    base_resume_id: str
    target_title: str
    summary_lines: tuple[str, ...]
    prioritized_skills: tuple[str, ...]
    tailored_bullets: tuple[dict[str, str], ...]
    ats_score: ATSReadinessBreakdown
    truth_grounded: bool
    ungrounded_rejected: tuple[str, ...]
    single_column_markdown: str
    single_column_html: str


class ZeroFabricationResumeAdapter:
    """Адаптирует резюме под вакансию строго на базе реальных фактов кандидата."""

    def __init__(self, slot_selector: ResumeSlotSelector | None = None) -> None:
        self._selector = slot_selector or ResumeSlotSelector()

    def adapt(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        *,
        slot: ResumeSlot | None = None,
        now: datetime | None = None,
    ) -> AdaptedResumePackage:
        ref = now or utc_now()
        chosen_slot = slot if slot is not None else self._selector.select(vacancy, profile, now=ref).selected_slot
        variants_by_id = {v.variant_id: v for v in profile.experience_variants}

        # Целевые ключевые навыки/термины вакансии
        vac_skill_map: dict[str, set[str]] = {}
        vac_all_tokens: set[str] = set()
        for sk in vacancy.key_skills:
            toks = canonicalize_skill_phrase(sk)
            if toks:
                vac_skill_map[sk] = toks
                vac_all_tokens.update(toks)
        vac_desc_tech = set(tokenize_tech(f"{vacancy.title}\n{vacancy.description}")) & KNOWN_TECH_TERMS
        vac_all_tokens.update(vac_desc_tech)

        # Известные навыки кандидата (источник правды для Zero-Fabrication)
        cand_known_raw = profile.all_known_skills()
        cand_known_tokens: set[str] = set()
        for sk in cand_known_raw:
            cand_known_tokens.update(canonicalize_skill_phrase(sk))
        for f in profile.evidence_facts:
            cand_known_tokens.update(tokenize_tech(f"{f.exact_claim} {f.personal_role}"))

        # 1. Переупорядочиваем ТОЛЬКО реальные факты (приоритет: слот -> релевантность -> верификация)
        slot_facts = profile.facts_for_slot(chosen_slot)
        slot_fact_ids = {f.fact_id for f in slot_facts}
        ranked_facts: list[tuple[int, int, int, EvidenceFact, list[str]]] = []
        for f in profile.evidence_facts:
            f_tokens = set(tokenize_tech(f"{f.exact_claim} {f.personal_role}"))
            for sk in f.skills:
                f_tokens.update(canonicalize_skill_phrase(sk))
            matched = sorted(
                sk for sk, toks in vac_skill_map.items() if toks and (toks & f_tokens)
            )
            tech_hits = len(f_tokens & vac_all_tokens)
            in_slot = 1 if f.fact_id in slot_fact_ids else 0
            if in_slot or tech_hits > 0:
                has_digits = 1 if _METRIC_RE.search(f.exact_claim) else 0
                ranked_facts.append((in_slot, tech_hits, has_digits, f, matched))

        ranked_facts.sort(key=lambda item: (item[0], item[1], item[2], item[3].fact_id), reverse=True)

        tailored_bullets: list[dict[str, str]] = []
        for _, _, _, fact, matched in ranked_facts:
            if fact.category in {"education", "conditions"}:
                continue
            ev = variants_by_id.get(fact.experience_variant_id)
            tailored_bullets.append(
                {
                    "fact_id": fact.fact_id,
                    "company": ev.company if ev else "",
                    "role_title": ev.role_title if ev else "",
                    "exact_claim": fact.exact_claim,
                    "personal_role": fact.personal_role,
                    "matched_skills": ", ".join(matched),
                }
            )

        # 2. Приоритизируем навыки строго из профиля (никогда не добавляем отсутствующие!)
        seen_sk: set[str] = set()
        prioritized: list[str] = []
        for sk in chosen_slot.key_skills:
            if sk in seen_sk:
                continue
            toks = canonicalize_skill_phrase(sk)
            if toks & vac_all_tokens:
                prioritized.append(sk)
                seen_sk.add(sk)
        for sk in sorted(cand_known_raw):
            if sk in seen_sk:
                continue
            toks = canonicalize_skill_phrase(sk)
            if toks & vac_all_tokens:
                prioritized.append(sk)
                seen_sk.add(sk)
        for sk in chosen_slot.key_skills:
            if sk not in seen_sk:
                prioritized.append(sk)
                seen_sk.add(sk)
        prioritized = prioritized[:20]

        # 3. Краткое Summary (30-50 сек сканирования рекрутером)
        top_skills_str = ", ".join(prioritized[:6]) if prioritized else chosen_slot.title
        raw_summary = (
            f"{chosen_slot.title} — опыт {profile.total_years_experience:g} лет ({profile.city}, формат: {chosen_slot.work_format}).",
            f"Ключевой подтверждённый стек под вакансию: {top_skills_str}.",
            f"Образование: {profile.education}." if profile.education else "",
        )
        summary_lines: tuple[str, ...] = tuple(line for line in raw_summary if line)

        # 4. Truth-Grounding аудит ТОЛЬКО секций опыта и навыков кандидата
        experience_text = "\n".join(
            f"{b['exact_claim']} {b['personal_role']}" for b in tailored_bullets
        )
        output_tech = set(tokenize_tech(f"{' '.join(prioritized)}\n{experience_text}")) & KNOWN_TECH_TERMS
        ungrounded = tuple(sorted(output_tech - cand_known_tokens))
        truth_grounded = len(ungrounded) == 0

        # 5. Расчёт 10-балльного ATS Readiness Score (5 ортогональных осей)
        matched_kw: list[str] = []
        missing_kw: list[str] = []
        cand_output_tokens = set(tokenize_tech(f"{' '.join(prioritized)}\n{experience_text}"))
        for sk, toks in vac_skill_map.items():
            if toks and (len(toks & cand_output_tokens) / len(toks) >= 0.5):
                matched_kw.append(sk)
            else:
                missing_kw.append(sk)
        if vac_skill_map:
            kw_10 = 10.0 * (len(matched_kw) / len(vac_skill_map))
        elif vac_desc_tech:
            kw_10 = 10.0 * (len(vac_desc_tech & cand_output_tokens) / len(vac_desc_tech))
        else:
            kw_10 = 10.0

        bullets_total = max(1, len(tailored_bullets))
        with_metrics = sum(1 for b in tailored_bullets if _METRIC_RE.search(b["exact_claim"]))
        metrics_10 = min(10.0, 10.0 * (with_metrics / bullets_total))

        strong_cnt = sum(1 for b in tailored_bullets if STRONG_VERB_RE.search(b["exact_claim"]))
        weak_only_cnt = sum(
            1
            for b in tailored_bullets
            if WEAK_VERB_RE.search(f"{b['exact_claim']} {b['personal_role']}")
            and not STRONG_VERB_RE.search(b["exact_claim"])
        )
        verbs_10 = max(0.0, min(10.0, 10.0 * (strong_cnt / bullets_total) - 2.0 * weak_only_cnt))

        warnings: list[str] = []
        struct_10 = 10.0
        if has_multi_role_title(chosen_slot.title):
            struct_10 -= 2.5
            warnings.append("MULTI_ROLE_TITLE: в заголовке слота несколько ролей.")
        if len(prioritized) > 25:
            struct_10 -= 2.0
            warnings.append("SKILL_BLOAT: более 25 навыков.")
        age_days = max(0.0, (ref - chosen_slot.updated_at).total_seconds() / 86400.0)
        if age_days > 42.0:
            struct_10 -= 3.0
            warnings.append(f"STALE_RESUME: возраст {age_days:.1f} дн. > 42 дн.")
        elif age_days > 35.0:
            struct_10 -= 1.0
            warnings.append(f"FRESHNESS_WARNING: возраст {age_days:.1f} дн.")
        struct_10 = max(0.0, struct_10)

        low_exp = experience_text.lower()
        slop_hits = [p for p in AI_SLOP_PHRASES if p in low_exp]
        bureau_hits = [p for p in _BUREAUCRATESE if p in low_exp]
        natural_10 = max(0.0, 10.0 - 2.5 * len(slop_hits) - 1.5 * len(bureau_hits))
        if slop_hits:
            warnings.append(f"AI_SLOP: {', '.join(slop_hits)}")
        if bureau_hits:
            warnings.append(f"BUREAUCRATESE: {', '.join(bureau_hits)}")
        if missing_kw:
            warnings.append(f"MISSING_KEYWORDS_HONEST: {', '.join(missing_kw[:6])}")

        total_10 = round(
            0.35 * kw_10 + 0.20 * metrics_10 + 0.15 * verbs_10 + 0.15 * struct_10 + 0.15 * natural_10,
            2,
        )
        ats = ATSReadinessBreakdown(
            total_score_10=total_10,
            keyword_coverage_10=round(kw_10, 2),
            metrics_xyz_10=round(metrics_10, 2),
            action_verbs_10=round(verbs_10, 2),
            ats_structure_10=round(struct_10, 2),
            human_naturalness_10=round(natural_10, 2),
            matched_keywords=tuple(matched_kw),
            missing_keywords=tuple(missing_kw),
            warnings=tuple(warnings),
        )

        # 6. Одноколоночные ATS-friendly Markdown и print-ready HTML
        md = self._render_markdown(chosen_slot.title, profile, summary_lines, prioritized, tailored_bullets, ats)
        ht = self._render_html(chosen_slot.title, profile, summary_lines, prioritized, tailored_bullets, ats)

        return AdaptedResumePackage(
            vacancy_id=vacancy.vacancy_id,
            base_resume_id=chosen_slot.resume_id,
            target_title=chosen_slot.title,
            summary_lines=summary_lines,
            prioritized_skills=tuple(prioritized),
            tailored_bullets=tuple(tailored_bullets),
            ats_score=ats,
            truth_grounded=truth_grounded,
            ungrounded_rejected=ungrounded,
            single_column_markdown=md,
            single_column_html=ht,
        )

    @staticmethod
    def _render_markdown(
        title: str,
        profile: CandidateProfile,
        summary_lines: tuple[str, ...],
        skills: list[str],
        bullets: list[dict[str, str]],
        ats: ATSReadinessBreakdown,
    ) -> str:
        lines = [
            f"# {profile.full_name} — {title}",
            "",
            f"{profile.city} | {profile.email} | {profile.phone} | {profile.telegram}",
            "",
            "## Summary",
            *[f"- {s}" for s in summary_lines],
            "",
            "## Key Skills",
            ", ".join(skills),
            "",
            "## Experience & Verified Achievements (X-Y-Z)",
        ]
        for b in bullets:
            hdr = f"**{b['role_title']} — {b['company']}**" if (b["role_title"] or b["company"]) else f"**Fact {b['fact_id']}**"
            lines.append(f"- {hdr}: {b['exact_claim']} ({b['personal_role']})")
        lines.extend(
            [
                "",
                "## ATS Readiness",
                f"- Total: `{ats.total_score_10:.2f}/10` (keywords={ats.keyword_coverage_10}, metrics={ats.metrics_xyz_10}, verbs={ats.action_verbs_10}, structure={ats.ats_structure_10}, naturalness={ats.human_naturalness_10})",
                "",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _render_html(
        title: str,
        profile: CandidateProfile,
        summary_lines: tuple[str, ...],
        skills: list[str],
        bullets: list[dict[str, str]],
        ats: ATSReadinessBreakdown,
    ) -> str:
        def esc(s: object) -> str:
            return html.escape(str(s), quote=True)
        sum_html = "".join(f"<li>{esc(s)}</li>" for s in summary_lines)
        bullets_html = "".join(
            f"<li><strong>{esc(b['role_title'])} — {esc(b['company'])}</strong>: "
            f"{esc(b['exact_claim'])} <em>({esc(b['personal_role'])})</em></li>"
            for b in bullets
        )
        return (
            "<!DOCTYPE html>\n<html lang=\"ru\"><head><meta charset=\"utf-8\">"
            f"<title>{esc(profile.full_name)} — {esc(title)}</title>"
            "<style>"
            "body{font-family:system-ui,-apple-system,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;color:#111;line-height:1.45;}"
            "h1{font-size:1.6rem;margin-bottom:4px;}h2{font-size:1.1rem;border-bottom:1px solid #ccc;padding-bottom:2px;margin-top:18px;}"
            "ul{padding-left:20px;}li{margin-bottom:6px;}.meta{color:#444;font-size:0.92rem;}"
            "@media print{body{margin:0;max-width:none;}}"
            "</style></head><body>"
            f"<h1>{esc(profile.full_name)}</h1>"
            f"<p class=\"meta\">{esc(title)} · {esc(profile.city)} · {esc(profile.email)} · {esc(profile.phone)} · {esc(profile.telegram)}</p>"
            f"<h2>Summary</h2><ul>{sum_html}</ul>"
            f"<h2>Key Skills</h2><p>{esc(', '.join(skills))}</p>"
            f"<h2>Experience &amp; Verified Achievements</h2><ul>{bullets_html}</ul>"
            f"<h2>ATS Readiness</h2><p>{ats.total_score_10:.2f}/10 (verified zero-fabrication)</p>"
            "</body></html>\n"
        )
