"""LLM-провайдеры: LocalHeuristicLLMProvider (оффлайн MVP) и OpenAICompatibleLLMProvider (с PII-маскированием)."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any, Final

from hh_agent.application.nlp_guard import extract_positive_tech_terms
from hh_agent.application.pii import PIIRedactor
from hh_agent.application.scoring import KNOWN_TECH_TERMS, SYNONYM_MAP, canonicalize_skill_phrase, tokenize_tech
from hh_agent.domain.errors import LLMParseError
from hh_agent.domain.models import (
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    VacancyRequirement,
    Verdict,
)
from hh_agent.safety.url_guard import ensure_safe_url

YEARS_RE = re.compile(r"от\s*(\d+(?:[.,]\d+)?)\s*(?:лет|года|год)", re.IGNORECASE)
_PLACEHOLDER_NAMES: Final = frozenset({"кандидат", "candidate", "user", "локальный кандидат", "demo"})


def _safe_signature(full_name: str) -> str:
    clean = full_name.strip()
    if not clean or clean.casefold() in _PLACEHOLDER_NAMES:
        return "[Ваше имя]"
    return clean


def extract_json_object(raw: str, required_keys: tuple[str, ...] = ()) -> dict[str, Any]:
    """Терпимо извлекает первый валидный JSON-объект из прозы или markdown-блоков LLM."""
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(raw):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(raw[idx:])
        except ValueError:
            continue
        if isinstance(obj, dict) and all(k in obj for k in required_keys):
            return obj
    raise LLMParseError("В ответе LLM отсутствует валидный JSON-объект с нужными ключами")


class LocalHeuristicLLMProvider:
    """Детерминированный локальный провайдер для тестов, демо и нулевой стоимости MVP."""

    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        requirements: list[VacancyRequirement] = []
        desc = vacancy.description
        lower = desc.lower()

        # 1. Проверка жёсткого порога по стажу (cutoff)
        years_match = YEARS_RE.search(desc)
        if years_match:
            years = float(years_match.group(1).replace(",", "."))
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_years",
                    text=f"Опыт работы от {years:g} лет",
                    is_mandatory=True,
                    is_cutoff=True,
                    min_years=years,
                )
            )

        # 2. Высшее образование (cutoff)
        if "высшее" in lower:
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_edu",
                    text="Высшее техническое образование",
                    is_mandatory=True,
                    is_cutoff=True,
                )
            )

        # 3. Очный формат в другом городе (cutoff)
        if vacancy.work_format.lower() == "office" and vacancy.area:
            requirements.append(
                VacancyRequirement(
                    criterion_id="req_office_city",
                    text=f"Очный формат работы в городе {vacancy.area}",
                    is_mandatory=True,
                    is_cutoff=True,
                )
            )

        # 4. Делим описание на обязательную и желательную части
        desirable_text = ""
        mandatory_text = desc
        if "желательно:" in lower:
            idx = lower.index("желательно:")
            mandatory_text = desc[:idx]
            desirable_text = desc[idx:]

        mand_tokens = extract_positive_tech_terms(mandatory_text, KNOWN_TECH_TERMS, SYNONYM_MAP)
        des_tokens = extract_positive_tech_terms(desirable_text, KNOWN_TECH_TERMS, SYNONYM_MAP) - mand_tokens

        # Добавляем key_skills в обязательные, если они не попали в желательные
        skill_tokens_added: set[str] = set()
        for skill in vacancy.key_skills:
            st = canonicalize_skill_phrase(skill)
            tech = st & KNOWN_TECH_TERMS
            target = tech if tech else st
            if not target:
                continue
            key = ",".join(sorted(target))
            if key in skill_tokens_added:
                continue
            skill_tokens_added.add(key)
            is_des = bool(tech) and tech.issubset(des_tokens)
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_skill_{len(requirements) + 1}",
                    text=skill,
                    is_mandatory=not is_des,
                    is_cutoff=False,
                    required_skills=tuple(sorted(target)),
                )
            )

        # Добавляем важные тех-навыки из описания, которых не было в key_skills
        existing_tech: set[str] = set()
        for req in requirements:
            existing_tech.update(req.required_skills)

        for tech_name in sorted(mand_tokens - existing_tech):
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_mand_{tech_name}",
                    text=f"Практический опыт с {tech_name}",
                    is_mandatory=True,
                    is_cutoff=False,
                    required_skills=(tech_name,),
                )
            )
        for tech_name in sorted(des_tokens - existing_tech):
            requirements.append(
                VacancyRequirement(
                    criterion_id=f"req_des_{tech_name}",
                    text=f"Желателен опыт с {tech_name}",
                    is_mandatory=False,
                    is_cutoff=False,
                    required_skills=(tech_name,),
                )
            )

        return requirements

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        _ = slot

        # Порог по стажу
        if requirement.min_years is not None:
            edu_fact = next((f for f in facts if f.category == "education"), facts[0] if facts else None)
            if profile.total_years_experience >= requirement.min_years and edu_fact:
                return CriterionEvaluation(
                    criterion_id=requirement.criterion_id,
                    criterion_text=requirement.text,
                    is_mandatory=requirement.is_mandatory,
                    is_cutoff=requirement.is_cutoff,
                    verdict=Verdict.YES,
                    source="resume",
                    cited_fact_ids=(edu_fact.fact_id,),
                    verbatim_quote=edu_fact.exact_claim,
                    reasoning=f"Стаж {profile.total_years_experience:g} лет >= {requirement.min_years:g} лет.",
                )
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=Verdict.NO,
                source="resume",
                cited_fact_ids=(),
                verbatim_quote="",
                reasoning=f"Стаж {profile.total_years_experience:g} лет меньше порога {requirement.min_years:g} лет.",
            )

        # Порог по высшему образованию
        if "высшее" in requirement.text.lower():
            edu_fact = next((f for f in facts if "высшее" in f.exact_claim.lower()), None)
            if edu_fact:
                return CriterionEvaluation(
                    criterion_id=requirement.criterion_id,
                    criterion_text=requirement.text,
                    is_mandatory=requirement.is_mandatory,
                    is_cutoff=requirement.is_cutoff,
                    verdict=Verdict.YES,
                    source="resume",
                    cited_fact_ids=(edu_fact.fact_id,),
                    verbatim_quote=edu_fact.exact_claim,
                    reasoning="Высшее образование подтверждено текстом факта.",
                )

        # Порог по очному формату в городе
        if "очный формат" in requirement.text.lower():
            cond_fact = next((f for f in facts if f.category == "conditions"), None)
            city_ok = profile.city.strip().lower() in requirement.text.lower()
            if city_ok and cond_fact:
                return CriterionEvaluation(
                    criterion_id=requirement.criterion_id,
                    criterion_text=requirement.text,
                    is_mandatory=requirement.is_mandatory,
                    is_cutoff=requirement.is_cutoff,
                    verdict=Verdict.YES,
                    source="resume",
                    cited_fact_ids=(cond_fact.fact_id,),
                    verbatim_quote=cond_fact.exact_claim,
                    reasoning="Город и очный формат совпадают.",
                )
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=Verdict.NO,
                source="resume",
                cited_fact_ids=(),
                verbatim_quote="",
                reasoning="Город очной работы не совпадает с локацией кандидата.",
            )

        # Обычные технические требования и навыки (приоритет доменным фактам над образованием/условиями)
        req_tokens = set(requirement.required_skills) or canonicalize_skill_phrase(requirement.text)
        best_fact: EvidenceFact | None = None
        best_key: tuple[int, int, int] = (0, 0, 0)
        for fact in facts:
            claim_tokens = set(tokenize_tech(fact.exact_claim))
            meta_tokens = set(claim_tokens)
            for skill in fact.skills:
                meta_tokens.update(canonicalize_skill_phrase(skill))
            claim_hit = len(req_tokens & claim_tokens)
            meta_hit = len(req_tokens & meta_tokens)
            domain_priority = 1 if fact.category not in {"education", "conditions"} else 0
            key = (meta_hit, claim_hit, domain_priority)
            if meta_hit > 0 and key > best_key:
                best_key = key
                best_fact = fact

        best_overlap = best_key[0]
        if best_fact is None or best_overlap == 0:
            # Cross-slot fallback только для желательных критериев (честный PARTIALLY + Proactive Chat Kit)
            if not requirement.is_mandatory:
                cross = next(
                    (
                        f
                        for f in profile.evidence_facts
                        if req_tokens
                        & (set(tokenize_tech(f.exact_claim)) | {s.lower() for s in f.skills})
                    ),
                    None,
                )
                if cross is not None:
                    return CriterionEvaluation(
                        criterion_id=requirement.criterion_id,
                        criterion_text=requirement.text,
                        is_mandatory=requirement.is_mandatory,
                        is_cutoff=requirement.is_cutoff,
                        verdict=Verdict.PARTIALLY,
                        source="resume",
                        cited_fact_ids=(cross.fact_id,),
                        verbatim_quote=cross.exact_claim,
                        reasoning="Есть смежный опыт в другом резюме профиля (стоит уточнить в чате).",
                    )
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=Verdict.NO,
                source="resume",
                cited_fact_ids=(),
                verbatim_quote="",
                reasoning="Подтверждающий факт не найден в выбранном слоте резюме.",
            )

        # Если требование упоминает kubernetes и в факте есть ограничение "без самостоятельного" -> PARTIALLY
        lower_claim = best_fact.exact_claim.lower()
        partial = (
            best_overlap < len(req_tokens)
            or "без самостоятельного" in lower_claim
            or "тестовые сервисы" in lower_claim
        )
        verdict = Verdict.PARTIALLY if partial else Verdict.YES
        return CriterionEvaluation(
            criterion_id=requirement.criterion_id,
            criterion_text=requirement.text,
            is_mandatory=requirement.is_mandatory,
            is_cutoff=requirement.is_cutoff,
            verdict=verdict,
            source="resume",
            cited_fact_ids=(best_fact.fact_id,),
            verbatim_quote=best_fact.exact_claim,
            reasoning="Совпадение подтверждено дословной цитатой факта.",
        )

    def generate_cover_letter(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        judge_report: JudgeReport,
        facts: list[EvidenceFact],
        profile: CandidateProfile,
        letter_style: str = "direct_tech_bullets",
        osint_hint: str | None = None,
    ) -> str:
        fact_map = {f.fact_id: f for f in facts}
        chosen_claims: list[str] = []
        used_ids: set[str] = set()
        for ev in judge_report.evaluations:
            if ev.verdict == Verdict.YES and ev.cited_fact_ids:
                fid = ev.cited_fact_ids[0]
                fact = fact_map.get(fid)
                if fact and fid not in used_ids and fact.category not in {"education", "conditions"}:
                    used_ids.add(fid)
                    chosen_claims.append(fact.exact_claim)
            if len(chosen_claims) >= 3:
                break

        if not chosen_claims and facts:
            chosen_claims.append(facts[0].exact_claim)

        gap_sentence = ""
        if judge_report.proactive_chat_gaps:
            gap_name = judge_report.proactive_chat_gaps[0]["criterion_text"]
            gap_sentence = (
                f"По пункту «{gap_name}» у меня есть практическая база без полного прод-масштаба — "
                "готов детально ответить на уточняющие вопросы."
            )

        sig = _safe_signature(profile.full_name)
        if letter_style == "osint_problem_fit" and osint_hint:
            bullets = "\n".join(f"• {claim}" for claim in chosen_claims[:2])
            return (
                f"Здравствуйте! Откликаюсь на «{vacancy.title}» в {vacancy.employer_name} ({slot.title}).\n\n"
                f"По контексту вашей команды ({osint_hint}) наиболее релевантный опыт:\n{bullets}\n\n"
                f"Готов кратко разобрать задачи на созвоне. {sig}."
            )
        if letter_style == "concise_star":
            top = chosen_claims[0]
            return (
                f"Здравствуйте! Интересна позиция «{vacancy.title}» в {vacancy.employer_name} ({slot.title}). "
                f"Ключевой измеримый результат: {top}\n\n"
                f"{gap_sentence + chr(10) + chr(10) if gap_sentence else ''}"
                f"Открыт к короткому техническому диалогу. {sig}."
            )

        bullets = "\n".join(f"• {claim}" for claim in chosen_claims)
        gap_block = f"\n\n{gap_sentence}" if gap_sentence else ""
        return (
            f"Здравствуйте! Откликаюсь на позицию «{vacancy.title}» в {vacancy.employer_name} "
            f"(резюме: {slot.title}).\n\n"
            f"Релевантный практический опыт:\n{bullets}{gap_block}\n\n"
            f"Буду признателен за короткий технический диалог, чтобы обсудить задачи команды. "
            f"{sig}."
        )

    def generate_chat_reply(self, question: str, relevant_facts: list[EvidenceFact]) -> str:
        _ = question
        parts = []
        for fact in relevant_facts[:2]:
            role = f" Личная роль: {fact.personal_role}" if fact.personal_role else ""
            parts.append(f"{fact.exact_claim}{role}")
        return " ".join(parts)


class OpenAICompatibleLLMProvider:
    """Адаптер для OpenAI / OpenRouter / Ollama / vLLM с обязательным PIIRedactor (152-ФЗ)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        redactor: PIIRedactor | None = None,
        timeout: int = 30,
        max_retries: int = 2,
        allow_private_url: bool = True,
        ru_cloud_only: bool = True,
        cache_repo: Any | None = None,
    ) -> None:
        self.base_url = ensure_safe_url(
            base_url,
            require_https=not allow_private_url,
            allow_private=allow_private_url,
            ru_cloud_only=ru_cloud_only,
            resolve_dns=False,
        )
        self.api_key = api_key
        self.model = model
        self.redactor = redactor or PIIRedactor()
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.allow_private_url = allow_private_url
        self.ru_cloud_only = ru_cloud_only
        self.cache_repo = cache_repo
        self._fallback = LocalHeuristicLLMProvider()

    def _chat(self, system_prompt: str, user_prompt: str, known_names: Sequence[str] = ()) -> str:
        # Повторная проверка перед запросом (защита от DNS rebinding)
        safe_base = ensure_safe_url(
            self.base_url,
            require_https=not self.allow_private_url,
            allow_private=self.allow_private_url,
            ru_cloud_only=self.ru_cloud_only,
            resolve_dns=True,
        )
        safe = self.redactor.redact(user_prompt, known_names=list(known_names))

        # Правило hh.ru: «лучший запрос к LLM — не отправленный» (content-hash cache)
        cache_key = hashlib.sha256(
            f"{self.model}|{system_prompt}|{safe.text}".encode()
        ).hexdigest()
        if self.cache_repo is not None:
            cached = self.cache_repo.llm_cache_get(cache_key)
            if cached is not None:
                return self.redactor.restore(cached, safe.mapping)
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": safe.text},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body_bytes = json.dumps(payload).encode("utf-8")

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                f"{safe_base}/chat/completions",
                data=body_bytes,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                if self.cache_repo is not None:
                    self.cache_repo.llm_cache_set(cache_key, self.model, content)
                return self.redactor.restore(content, safe.mapping)
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(min(2 ** attempt, 8))
        raise LLMParseError(f"LLM недоступен после {self.max_retries + 1} попыток: {type(last_exc).__name__}")

    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        return self._fallback.extract_requirements(vacancy)

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        """Пытается получить структурированный вердикт от LLM; при ошибке откатывается к правилам (ADR 0005)."""
        facts_block = "\n".join(f"- [{f.fact_id}] {f.exact_claim}" for f in facts[:12])
        sys_p = (
            'Оцени критерий строго по фактам ниже. Верни только JSON: '
            '{"verdict":"yes|partially|no","fact_id":"...","verbatim_quote":"...","reasoning":"..."}.'
        )
        try:
            raw = self._chat(sys_p, f"Критерий: {requirement.text}\nФакты:\n{facts_block}", known_names=[profile.full_name])
            parsed = extract_json_object(raw, required_keys=("verdict",))
            verdict = Verdict(str(parsed["verdict"]).lower())
            fid = str(parsed.get("fact_id") or "")
            return CriterionEvaluation(
                criterion_id=requirement.criterion_id,
                criterion_text=requirement.text,
                is_mandatory=requirement.is_mandatory,
                is_cutoff=requirement.is_cutoff,
                verdict=verdict,
                source="resume",
                cited_fact_ids=(fid,) if fid else (),
                verbatim_quote=str(parsed.get("verbatim_quote") or ""),
                reasoning=str(parsed.get("reasoning") or ""),
            )
        except Exception:
            return self._fallback.evaluate_criterion(requirement, facts, slot, profile)

    def generate_cover_letter(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        judge_report: JudgeReport,
        facts: list[EvidenceFact],
        profile: CandidateProfile,
    ) -> str:
        sys_p = (
            "Напиши короткое деловое сопроводительное письмо (350–900 символов) на русском языке "
            "строго на основе переданных фактов. Без штампов, без копирования текста вакансии."
        )
        facts_block = "\n".join(f"- [{f.fact_id}] {f.exact_claim}" for f in facts[:5])
        user_p = f"Вакансия: {vacancy.title} ({vacancy.employer_name})\nРезюме: {slot.title}\nФакты:\n{facts_block}"
        return self._chat(sys_p, user_p, known_names=[profile.full_name])

    def generate_chat_reply(self, question: str, relevant_facts: list[EvidenceFact]) -> str:
        sys_p = (
            "Ответь кратко (1–3 предложения) только по фактам ниже. "
            "Не выдумывай опыт, не используй слова 'это/там/см. выше'."
        )
        facts_block = "\n".join(f"- {f.exact_claim} (роль: {f.personal_role})" for f in relevant_facts)
        return self._chat(sys_p, f"Вопрос: {question}\nФакты:\n{facts_block}")
