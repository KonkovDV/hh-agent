"""Стадия оффера: разбор формулировок договора (без юрконсультации) и Salary Gap Analyzer."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from hh_agent.domain.salary_tax import whole_net_rub

LEGAL_DISCLAIMER = (
    "Информационный разбор формулировок, не является юридической консультацией. "
    "Перед подписанием проконсультируйтесь с профильным юристом."
)

_CLAUSE_PATTERNS: tuple[tuple[str, re.Pattern[str], re.Pattern[str] | None, str], ...] = (
    (
        "non_compete",
        re.compile(r"\b(?:неконкуренц|non-compete|не\s+работать\s+у\s+конкурент|переманивани)\w*", re.IGNORECASE),
        re.compile(r"\b(?:после\s+увольнения|12\s+месяцев|2\s+года|штраф|post-employment)\w*", re.IGNORECASE),
        "Ограничение трудоустройства после увольнения требует проверки на применимость по ТК РФ.",
    ),
    (
        "ip",
        re.compile(r"\b(?:интеллектуальн|исключительн\w+\s+прав|авторск\w+\s+прав|intellectual\s+property|\bip\b)", re.IGNORECASE),
        re.compile(r"\b(?:в\s+нерабочее\s+время|все\s+результаты|любые\s+идеи|outside\s+work\s+hours|all\s+inventions)\b", re.IGNORECASE),
        "Широкая передача прав на личные/внерабочие проекты требует отдельного исключения.",
    ),
    (
        "equity",
        re.compile(r"\b(?:опцион|акци|доли|вестинг|equity|vesting|cliff|rsu)\w*", re.IGNORECASE),
        re.compile(r"\b(?:аннулиру|сгорает|без\s+выкупа|forfeit|good\s+leaver|bad\s+leaver|4-year\s+cliff)\b", re.IGNORECASE),
        "Проверьте условия клиффа, вестинга и выкупа при прекращении договора.",
    ),
    (
        "termination",
        re.compile(r"\b(?:расторжени|увольнени|штраф|неустойк|termination|severance|notice\s+period)\w*", re.IGNORECASE),
        re.compile(r"\b(?:в\s+одностороннем\s+порядке|без\s+объяснения|penalty|liquidated\s+damages)\b", re.IGNORECASE),
        "Одностороннее расторжение или штрафные санкции повышают риск для работника.",
    ),
    (
        "benefits",
        re.compile(r"\b(?:дмс|отпуск|обучени|страхов|бонус\w*\s+пакет|benefits|health\s+insurance|pto)\w*", re.IGNORECASE),
        None,
        "Уточните письменную фиксацию льгот и порядок их изменения.",
    ),
    (
        "comp",
        re.compile(r"\b(?:оклад|вознаграждени|преми|зарплат|salary|compensation|base\s+pay|bonus)\w*", re.IGNORECASE),
        re.compile(r"\b(?:на\s+усмотрение\s+работодателя|по\s+договорённости|discretionary)\b", re.IGNORECASE),
        "Проверьте, какая часть дохода фиксирована в договоре, а какая носит дискреционный характер.",
    ),
)

_QUESTION_TEMPLATES: dict[str, str] = {
    "comp": "Какая часть вознаграждения фиксируется в окладе и по каким критериям начисляется переменная часть?",
    "benefits": "Закреплены ли льготы (ДМС, обучение, отпуск) в трудовом договоре или в изменяемом положении?",
    "ip": "Распространяется ли передача исключительных прав на личные пет-проекты, созданные вне рабочего времени?",
    "non_compete": "Имеет ли пункт о неконкуренции юридическую силу в применимой юрисдикции и предусмотрена ли компенсация?",
    "termination": "Каковы точные сроки уведомления, выплаты и основания прекращения договора для обеих сторон?",
    "equity": "Каков график вестинга, длительность клиффа и судьба накопленной доли при уходе по собственному желанию?",
}


@dataclass(frozen=True)
class Clause:
    clause_id: str
    clause_type: str
    excerpt: str
    red_flag: bool
    risk_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "clause_type": self.clause_type,
            "excerpt": self.excerpt,
            "red_flag": self.red_flag,
            "risk_note": self.risk_note,
        }


@dataclass(frozen=True)
class GapReport:
    desired_net_rub: int
    advertised_net_rub: int | None
    offered_net_rub: int
    delta_net_rub: int
    delta_pct: float
    delta_vs_advertised_rub: int | None
    geographic_discount_pushback: bool
    competing_offer_net_rub: int | None
    competing_offer_leverage: bool
    whole_rubles_exact: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "desired_net_rub": self.desired_net_rub,
            "advertised_net_rub": self.advertised_net_rub,
            "offered_net_rub": self.offered_net_rub,
            "delta_net_rub": self.delta_net_rub,
            "delta_pct": self.delta_pct,
            "delta_vs_advertised_rub": self.delta_vs_advertised_rub,
            "geographic_discount_pushback": self.geographic_discount_pushback,
            "competing_offer_net_rub": self.competing_offer_net_rub,
            "competing_offer_leverage": self.competing_offer_leverage,
            "whole_rubles_exact": self.whole_rubles_exact,
        }


def _split_contract_blocks(text: str) -> list[str]:
    """Разбивает текст договора на абзацы и предложения за O(n) без backtracking."""
    blocks: list[str] = []
    n = len(text)
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch in "\r\n":
            j = i
            newlines = 0
            while j < n and text[j] in "\r\n":
                if text[j] == "\r":
                    newlines += 1
                    j += 2 if j + 1 < n and text[j + 1] == "\n" else 1
                else:
                    newlines += 1
                    j += 1
            if newlines >= 2:
                chunk = text[start:i].strip()
                if chunk:
                    blocks.append(chunk)
                start = j
            i = j
            continue
        if ch in ".!?":
            j = i + 1
            if j < n and text[j].isspace():
                while j < n and text[j].isspace():
                    j += 1
                if j < n and (text[j].isdigit() or "A" <= text[j] <= "Z" or "А" <= text[j] <= "Я" or text[j] == "Ё"):
                    chunk = text[start : i + 1].strip()
                    if chunk:
                        blocks.append(chunk)
                    start = j
                i = j
                continue
        i += 1
    tail = text[start:].strip()
    if tail:
        blocks.append(tail)
    return blocks


class ContractCompanion:
    """Классифицирует формулировки договора и готовит вопросы юристу (без юрсовета)."""

    def read_contract(self, text: str) -> list[Clause]:
        blocks = _split_contract_blocks(text)
        clauses: list[Clause] = []
        for idx, block in enumerate(blocks, start=1):
            for ctype, match_rx, flag_rx, note in _CLAUSE_PATTERNS:
                if match_rx.search(block):
                    is_flag = bool(flag_rx.search(block)) if flag_rx is not None else False
                    clauses.append(
                        Clause(
                            clause_id=f"clause_{idx}",
                            clause_type=ctype,
                            excerpt=block[:320],
                            red_flag=is_flag,
                            risk_note=note if is_flag else "",
                        )
                    )
                    break
        return clauses

    def generate_lawyer_questions(self, clauses: Sequence[Clause]) -> dict[str, Any]:
        seen_types: set[str] = set()
        questions: list[dict[str, Any]] = []
        for clause in clauses:
            if clause.clause_type in seen_types and not clause.red_flag:
                continue
            seen_types.add(clause.clause_type)
            questions.append(
                {
                    "clause_id": clause.clause_id,
                    "clause_type": clause.clause_type,
                    "red_flag": clause.red_flag,
                    "question": _QUESTION_TEMPLATES[clause.clause_type],
                }
            )
        contract_disclaimer = LEGAL_DISCLAIMER
        return {
            "questions": questions,
            "red_flags_count": sum(1 for c in clauses if c.red_flag),
            "disclaimer": contract_disclaimer,
            "is_legal_advice": False,
        }


class SalaryGapAnalyzer:
    """Сравнивает желаемый, заявленный и предложенный доход в целых рублях без округления."""

    def analyze(
        self,
        desired: int,
        advertised: int | None,
        offered: int,
        *,
        currency: str = "RUR",
        gross: bool = False,
        same_market: bool = True,
        competing_offer: int | None = None,
    ) -> GapReport:
        if type(desired) is not int or desired <= 0:
            raise ValueError("desired должен быть положительным целым числом (net RUB)")
        offered_net = whole_net_rub(offered, currency, gross=gross)
        if offered_net is None:
            raise ValueError("offered должен быть корректной положительной суммой")
        advertised_net: int | None = None
        if advertised is not None:
            advertised_net = whole_net_rub(advertised, currency, gross=gross)
            if advertised_net is None:
                raise ValueError("advertised должен быть корректной положительной суммой")
        competing_net: int | None = None
        if competing_offer is not None:
            competing_net = whole_net_rub(competing_offer, currency, gross=gross)
            if competing_net is None:
                raise ValueError("competing_offer должен быть корректной положительной суммой")

        delta_net_rub = offered_net - desired
        delta_pct = round((delta_net_rub / desired) * 100.0, 2)
        delta_vs_adv = (offered_net - advertised_net) if advertised_net is not None else None
        geo_pushback = bool(same_market and advertised_net is not None and offered_net < advertised_net)
        comp_leverage = bool(competing_net is not None and competing_net > offered_net)
        return GapReport(
            desired_net_rub=desired,
            advertised_net_rub=advertised_net,
            offered_net_rub=offered_net,
            delta_net_rub=delta_net_rub,
            delta_pct=delta_pct,
            delta_vs_advertised_rub=delta_vs_adv,
            geographic_discount_pushback=geo_pushback,
            competing_offer_net_rub=competing_net,
            competing_offer_leverage=comp_leverage,
            whole_rubles_exact=True,
        )


def generate_negotiation_draft(gap_report: GapReport, contract_clauses: Sequence[Clause]) -> dict[str, Any]:
    """Готовит черновик ответа по офферу без отправки и без юридических рекомендаций."""
    points: list[str] = []
    if gap_report.delta_net_rub < 0:
        points.append(
            f"Предложенная сумма ({gap_report.offered_net_rub} ₽ net) ниже целевого ориентира "
            f"({gap_report.desired_net_rub} ₽ net) на {abs(gap_report.delta_net_rub)} ₽ ({abs(gap_report.delta_pct):.2f}%)."
        )
    if gap_report.geographic_discount_pushback and gap_report.advertised_net_rub is not None:
        points.append(
            f"В объявлении была указана сумма {gap_report.advertised_net_rub} ₽ net — "
            "прошу уточнить причину снижения при том же рынке и объёме задач."
        )
    if gap_report.competing_offer_leverage and gap_report.competing_offer_net_rub is not None:
        points.append(
            f"Параллельно рассматриваю альтернативный оффер на уровне {gap_report.competing_offer_net_rub} ₽ net."
        )
    lawyer_pack = ContractCompanion().generate_lawyer_questions(contract_clauses)
    draft_text = (
        "Здравствуйте! Благодарю за оффер. Перед финальным ответом прошу уточнить условия:\n- "
        + "\n- ".join(points or ["Подтвердить итоговый фиксированный доход и условия бонусной части."])
    )
    return {
        "draft_text": draft_text,
        "draft_only": True,
        "auto_send": False,
        "lawyer_questions": lawyer_pack["questions"],
        "disclaimer": lawyer_pack["disclaimer"],
        "is_legal_advice": False,
    }
