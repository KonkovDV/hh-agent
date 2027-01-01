"""Направленный граф навыков, оценка карьерного гэпа и объяснение соседнего ранга.

Переносит лучшие чистые алгоритмы из `KonkovDV/fsp-talent` (`matching.py`, `career_gap.py`)
без сторонних зависимостей:
- асимметричные направленные рёбра `SKILL_IMPLIES` (`postgresql` закрывает `sql` на 0.85,
  но обратное покрытие остаётся на уровне симметричного соседа `0.30`);
- веса доверия по силе доказательства (`verified_badge=1.0`, `fact_quoted=0.80`, `self_declared=0.55`);
- `analyze_career_gap()` — единственный недостающий навык, открывающий максимум вакансий;
- `explain_neighbor_edge()` — первый фактор в опубликованном порядке, отличающий позицию #i от #(i+1).

This service uses the ESCO classification of the European Commission (CC BY 4.0).
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Final

from hh_agent.domain.models import CandidateProfile, Vacancy

from .scoring import KNOWN_TECH_TERMS, SYNONYM_MAP, canonicalize_skill_phrase, tokenize_tech

ESCO_RU_SNAPSHOT_SHA256: Final[str] = "2874bf029ac89a2f809ae6f3e4985aace0c309b688014f7eef4f4f485221c0fb"
ESCO_ATTRIBUTION: Final[str] = "This service uses the ESCO classification of the European Commission (CC BY 4.0)."

SKILL_TRUST: Final[dict[str, float]] = {
    "verified_badge": 1.00,
    "fact_quoted": 0.80,
    "self_declared": 0.55,
}
_TRUST_RANK: Final[dict[str, int]] = {
    "self_declared": 1,
    "fact_quoted": 2,
    "verified_badge": 3,
}
RELATED_CREDIT: Final[float] = 0.30

# Более узкий инструмент покрывает базовый навык; обратное ребро НЕ подразумевается.
SKILL_IMPLIES: Final[dict[str, dict[str, float]]] = {
    "postgresql": {"sql": 0.85},
    "mysql": {"sql": 0.85},
    "clickhouse": {"sql": 0.70},
    "fastapi": {"python": 0.60},
    "django": {"python": 0.60},
    "flask": {"python": 0.60},
    "kubernetes": {"docker": 0.70},
    "typescript": {"javascript": 0.80},
    "nextjs": {"react": 0.75},
    "pytorch": {"python": 0.55, "ml": 0.80},
    "airflow": {"python": 0.50},
    "spark": {"sql": 0.55},
    # Агентная таксономия 2026–2027 (направленное покрытие без изменения SHA-256 снимка ESCO-RU)
    "mcp": {"llm-agents": 0.70},
    "a2a": {"llm-agents": 0.70},
    "orchestration": {"llm-agents": 0.75},
    "rag": {"llm": 0.65},
    "llm-agents": {"llm": 0.70},
}

SKILL_RELATED: Final[tuple[frozenset[str], ...]] = (
    frozenset({"postgresql", "mysql", "sql", "clickhouse"}),
    frozenset({"fastapi", "django", "flask"}),
    frozenset({"docker", "kubernetes"}),
    frozenset({"kafka", "rabbitmq"}),
    frozenset({"react", "vue", "angular", "nextjs"}),
    frozenset({"javascript", "typescript", "nodejs"}),
    frozenset({"go", "rust", "cpp"}),
    frozenset({"pytorch", "tensorflow", "ml"}),
    frozenset({"airflow", "spark"}),
    frozenset({"mcp", "a2a", "rag", "llm-agents", "orchestration"}),
)


_AGENTIC_SKILL_ALIASES: Final[dict[str, str]] = {
    "mcp": "mcp",
    "model context protocol": "mcp",
    "a2a": "a2a",
    "agent-to-agent": "a2a",
    "agent2agent": "a2a",
    "rag": "rag",
    "retrieval-augmented generation": "rag",
    "retrieval augmented generation": "rag",
    "llm-agents": "llm-agents",
    "llm agents": "llm-agents",
    "ai agents": "llm-agents",
    "ai-agents": "llm-agents",
    "ии-агенты": "llm-agents",
    "агентские системы": "llm-agents",
    "orchestration": "orchestration",
    "agent orchestration": "orchestration",
    "оркестрация агентов": "orchestration",
    "langgraph": "orchestration",
    "crewai": "orchestration",
    "autogen": "orchestration",
}
AGENTIC_SKILL_ALIASES: Final[dict[str, str]] = _AGENTIC_SKILL_ALIASES
PARSER_TECH_TERMS: Final[frozenset[str]] = KNOWN_TECH_TERMS | frozenset(AGENTIC_SKILL_ALIASES.values())
PARSER_SYNONYM_MAP: Final[dict[str, str]] = {**SYNONYM_MAP, **AGENTIC_SKILL_ALIASES}

# Эвристические веса агентских навыков (opt-in в career-gap --demand-weights; НЕ статистика живого рынка).
AGENTIC_SKILL_DEMAND_WEIGHTS: Final[dict[str, float]] = {
    "mcp": 1.35,
    "llm-agents": 1.30,
    "a2a": 1.25,
    "orchestration": 1.25,
    "rag": 1.20,
}


def skill_tokens(raw_skill: str) -> set[str]:
    low = " ".join(raw_skill.strip().casefold().split())
    if low in _AGENTIC_SKILL_ALIASES:
        return {_AGENTIC_SKILL_ALIASES[low]}
    return canonicalize_skill_phrase(raw_skill)


def _canon(skill: str) -> str:
    low = " ".join(skill.strip().casefold().split())
    if low in _AGENTIC_SKILL_ALIASES:
        return _AGENTIC_SKILL_ALIASES[low]
    tokens = canonicalize_skill_phrase(skill)
    if tokens:
        return next(iter(sorted(tokens)))
    return low


def _best_trust(current: str | None, candidate: str) -> str:
    if current is None:
        return candidate
    return candidate if _TRUST_RANK.get(candidate, 0) >= _TRUST_RANK.get(current, 0) else current


def build_candidate_skill_trust(profile: CandidateProfile) -> dict[str, str]:
    """Строит карту `canonical_skill -> strongest_trust_tier` по всему профилю."""
    trust: dict[str, str] = {}
    for slot in profile.resume_slots:
        for sk in slot.key_skills:
            for tok in skill_tokens(sk):
                trust[tok] = _best_trust(trust.get(tok), "self_declared")
    for fact in profile.evidence_facts:
        for sk in fact.skills:
            for tok in skill_tokens(sk):
                trust[tok] = _best_trust(trust.get(tok), "fact_quoted")
        claim_low = fact.exact_claim.casefold()
        for alias, canon in _AGENTIC_SKILL_ALIASES.items():
            if len(alias) >= 4 and alias in claim_low:
                trust[canon] = _best_trust(trust.get(canon), "fact_quoted")
        for tok in tokenize_tech(fact.exact_claim):
            trust[tok] = _best_trust(trust.get(tok), "fact_quoted")
    for vs in profile.verified_skills:
        for tok in skill_tokens(vs.skill):
            trust[tok] = _best_trust(trust.get(tok), "verified_badge")
    return trust


@dataclass(frozen=True)
class DirectedSkillCoverage:
    coverage_ratio: float
    weighted_score: float
    matched_exact: dict[str, float]
    matched_implied: dict[str, tuple[str, float]]
    matched_related: dict[str, tuple[str, float]]
    missing: tuple[str, ...]


def score_directed_skill_coverage(
    required_skills: Sequence[str],
    candidate_trust: Mapping[str, str],
) -> DirectedSkillCoverage:
    """Вычисляет направленное покрытие требуемых навыков с учётом силы доказательств."""
    reqs = list(dict.fromkeys(_canon(s) for s in required_skills if _canon(s)))
    if not reqs:
        return DirectedSkillCoverage(
            coverage_ratio=1.0,
            weighted_score=1.0,
            matched_exact={},
            matched_implied={},
            matched_related={},
            missing=(),
        )

    matched_exact: dict[str, float] = {}
    matched_implied: dict[str, tuple[str, float]] = {}
    matched_related: dict[str, tuple[str, float]] = {}
    missing: list[str] = []
    total = 0.0

    for req in reqs:
        if req in candidate_trust:
            credit = SKILL_TRUST.get(candidate_trust[req], 0.55)
            matched_exact[req] = round(credit, 4)
            total += credit
            continue

        best_imp: tuple[str, float] | None = None
        for tool, trust_name in candidate_trust.items():
            edge = SKILL_IMPLIES.get(tool, {}).get(req, 0.0)
            if edge <= 0.0:
                continue
            credit = edge * SKILL_TRUST.get(trust_name, 0.55)
            if best_imp is None or credit > best_imp[1]:
                best_imp = (tool, credit)
        if best_imp is not None:
            matched_implied[req] = (best_imp[0], round(best_imp[1], 4))
            total += best_imp[1]
            continue

        best_rel: tuple[str, float] | None = None
        for group in SKILL_RELATED:
            if req not in group:
                continue
            for sibling in sorted(group - {req}):
                if sibling in candidate_trust:
                    credit = RELATED_CREDIT * SKILL_TRUST.get(candidate_trust[sibling], 0.55)
                    if best_rel is None or credit > best_rel[1]:
                        best_rel = (sibling, credit)
        if best_rel is not None:
            matched_related[req] = (best_rel[0], round(best_rel[1], 4))
            total += best_rel[1]
            continue

        missing.append(req)

    covered = len(matched_exact) + len(matched_implied)
    return DirectedSkillCoverage(
        coverage_ratio=round(covered / len(reqs), 4),
        weighted_score=round(total / len(reqs), 4),
        matched_exact=matched_exact,
        matched_implied=matched_implied,
        matched_related=matched_related,
        missing=tuple(missing),
    )


def _expand_implied_set(skills: set[str]) -> set[str]:
    expanded = set(skills)
    for tool, targets in SKILL_IMPLIES.items():
        if tool in skills:
            expanded.update(targets.keys())
    return expanded


@dataclass(frozen=True)
class CareerGapItem:
    skill: str
    single_gap_unlocks: int
    total_mentions: int
    vacancy_ids_unlocked: tuple[str, ...]
    demand_weight: float = 1.0
    weighted_priority: float = 0.0


@dataclass(frozen=True)
class CareerGapReport:
    vacancies_analyzed: int
    top_unlock_skill: str | None
    top_unlock_count: int
    ranked_gaps: list[CareerGapItem]
    demand_weights_applied: bool = False
    demand_weights_note: str = ""


def analyze_career_gap(
    profile: CandidateProfile,
    vacancies: Sequence[Vacancy],
    *,
    use_demand_weights: bool = False,
    demand_weights: Mapping[str, float] | None = None,
) -> CareerGapReport:
    """Находит единственный недостающий навык, закрывающий максимум вакансий (`career_gap`)."""
    trust = build_candidate_skill_trust(profile)
    covered = _expand_implied_set(set(trust.keys()))
    weights_map: Mapping[str, float] = (
        demand_weights if demand_weights is not None else AGENTIC_SKILL_DEMAND_WEIGHTS
    )

    single_unlocks: dict[str, list[str]] = {}
    mentions: dict[str, int] = {}
    analyzed = 0

    for vac in vacancies:
        req_set = {_canon(s) for s in vac.key_skills if _canon(s)}
        if not req_set:
            continue
        analyzed += 1
        missing = req_set - covered
        for sk in missing:
            mentions[sk] = mentions.get(sk, 0) + 1
        if len(missing) == 1:
            sole = next(iter(missing))
            single_unlocks.setdefault(sole, []).append(vac.vacancy_id)

    def _weight(skill_name: str) -> float:
        if not use_demand_weights:
            return 1.0
        raw_w = float(weights_map.get(skill_name, 1.0))
        return raw_w if raw_w > 0.0 else 1.0

    def _priority(skill_name: str) -> float:
        return round(len(single_unlocks.get(skill_name, ())) * _weight(skill_name), 4)

    all_missing = sorted(
        mentions.keys(),
        key=lambda s: (-_priority(s), -len(single_unlocks.get(s, ())), -mentions[s], s)
        if use_demand_weights
        else (-len(single_unlocks.get(s, ())), -mentions[s], s),
    )
    ranked = [
        CareerGapItem(
            skill=sk,
            single_gap_unlocks=len(single_unlocks.get(sk, ())),
            total_mentions=mentions[sk],
            vacancy_ids_unlocked=tuple(sorted(single_unlocks.get(sk, ()))),
            demand_weight=_weight(sk),
            weighted_priority=_priority(sk),
        )
        for sk in all_missing
    ]
    top = ranked[0] if ranked and ranked[0].single_gap_unlocks > 0 else None
    return CareerGapReport(
        vacancies_analyzed=analyzed,
        top_unlock_skill=top.skill if top else None,
        top_unlock_count=top.single_gap_unlocks if top else 0,
        ranked_gaps=ranked[:20],
        demand_weights_applied=use_demand_weights,
        demand_weights_note=(
            "Применены эвристические веса агентского спроса (не являются статистикой живого рынка)."
            if use_demand_weights
            else ""
        ),
    )


def explain_neighbor_edge(
    higher_factors: Sequence[tuple[str, str, float]],
    lower_factors: Sequence[tuple[str, str, float]],
    *,
    min_gap: float = 1e-4,
) -> dict[str, Any] | None:
    """Возвращает первый фактор (в опубликованном порядке), ставящий позицию #i выше #(i+1)."""
    lower_map = {key: val for key, _, val in lower_factors}
    for key, label, higher_val in higher_factors:
        if key not in lower_map:
            continue
        gap = higher_val - lower_map[key]
        if gap > min_gap:
            return {
                "key": key,
                "label": label,
                "points": round(gap, 4),
                "text": f"Выше следующей позиции по фактору «{label}» (+{gap:.3f})",
            }
    return None


@dataclass(frozen=True)
class EscoSkillNode:
    """Узел локального снимка иерархии навыков ESCO-RU (CC BY 4.0)."""

    uri: str
    preferred_label_ru: str
    preferred_label_en: str
    isco_group: str
    parent_uri: str
    depth: int
    taxonomy_tokens: tuple[str, ...]


class EscoOntology:
    """Оффлайн-онтология ESCO-RU с проверкой SHA-256 и иерархическим расстоянием LCA.

    Формула расстояния: `d(u, v) = depth(u) + depth(v) - 2 * depth(LCA(u, v))`.
    """

    def __init__(self, nodes: Sequence[EscoSkillNode], *, sha256: str) -> None:
        by_uri: dict[str, EscoSkillNode] = {}
        token_index: dict[str, EscoSkillNode] = {}
        for node in nodes:
            if node.uri in by_uri:
                raise ValueError(f"ESCO_DUPLICATE_URI: {node.uri}")
            by_uri[node.uri] = node
        roots = [n for n in nodes if not n.parent_uri]
        if len(roots) != 1:
            raise ValueError(f"ESCO_INVALID_ROOT_COUNT: {len(roots)}")
        for node in nodes:
            if node.parent_uri and node.parent_uri not in by_uri:
                raise ValueError(f"ESCO_MISSING_PARENT: {node.parent_uri}")
            seen: set[str] = set()
            cur: EscoSkillNode | None = node
            steps = 0
            while cur is not None and cur.parent_uri:
                if cur.uri in seen:
                    raise ValueError(f"ESCO_CYCLE_DETECTED: {node.uri}")
                seen.add(cur.uri)
                cur = by_uri.get(cur.parent_uri)
                steps += 1
            if steps != node.depth:
                raise ValueError(f"ESCO_DEPTH_MISMATCH: {node.uri}")
            for tok in node.taxonomy_tokens:
                norm = tok.strip().casefold()
                if norm:
                    token_index[norm] = node
        self.nodes_by_uri = by_uri
        self._token_index = token_index
        self.sha256 = sha256

    @classmethod
    def from_bytes(cls, raw: bytes, *, expected_sha256: str | None = ESCO_RU_SNAPSHOT_SHA256) -> EscoOntology:
        digest = hashlib.sha256(raw).hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError(f"ESCO_SNAPSHOT_SHA256_MISMATCH: expected={expected_sha256}, actual={digest}")
        text = raw.decode("utf-8")
        reader = csv.DictReader(io.StringIO(text))
        required_cols = (
            "uri",
            "preferred_label_ru",
            "preferred_label_en",
            "isco_group",
            "parent_uri",
            "depth",
            "taxonomy_tokens",
        )
        if reader.fieldnames is None or any(col not in reader.fieldnames for col in required_cols):
            raise ValueError("ESCO_INVALID_CSV_HEADER")
        nodes: list[EscoSkillNode] = []
        for row in reader:
            raw_tokens = (row.get("taxonomy_tokens") or "").strip()
            toks = tuple(t.strip().casefold() for t in raw_tokens.split("|") if t.strip())
            nodes.append(
                EscoSkillNode(
                    uri=(row.get("uri") or "").strip(),
                    preferred_label_ru=(row.get("preferred_label_ru") or "").strip(),
                    preferred_label_en=(row.get("preferred_label_en") or "").strip(),
                    isco_group=(row.get("isco_group") or "").strip(),
                    parent_uri=(row.get("parent_uri") or "").strip(),
                    depth=int((row.get("depth") or "0").strip()),
                    taxonomy_tokens=toks,
                )
            )
        return cls(nodes, sha256=digest)

    @classmethod
    def from_csv(cls, path: Path, *, expected_sha256: str | None = ESCO_RU_SNAPSHOT_SHA256) -> EscoOntology:
        return cls.from_bytes(path.read_bytes(), expected_sha256=expected_sha256)

    @classmethod
    def load_default(cls) -> EscoOntology:
        raw = resources.files("hh_agent.data").joinpath("esco_ru_snapshot.csv").read_bytes()
        return cls.from_bytes(raw, expected_sha256=ESCO_RU_SNAPSHOT_SHA256)

    def resolve_token(self, skill_or_uri: str) -> EscoSkillNode | None:
        key = skill_or_uri.strip()
        if not key:
            return None
        if key in self.nodes_by_uri:
            return self.nodes_by_uri[key]
        low = key.casefold()
        if low in self._token_index:
            return self._token_index[low]
        canon = _canon(key)
        return self._token_index.get(canon)

    def _ancestors(self, node: EscoSkillNode) -> list[EscoSkillNode]:
        chain: list[EscoSkillNode] = []
        cur: EscoSkillNode | None = node
        while cur is not None:
            chain.append(cur)
            cur = self.nodes_by_uri.get(cur.parent_uri) if cur.parent_uri else None
        return chain

    def lca(self, skill_or_uri_a: str, skill_or_uri_b: str) -> EscoSkillNode:
        node_a = self.resolve_token(skill_or_uri_a)
        node_b = self.resolve_token(skill_or_uri_b)
        if node_a is None or node_b is None:
            raise KeyError(f"ESCO_SKILL_NOT_FOUND: ({skill_or_uri_a!r}, {skill_or_uri_b!r})")
        ancestors_a = {n.uri for n in self._ancestors(node_a)}
        for anc in self._ancestors(node_b):
            if anc.uri in ancestors_a:
                return anc
        raise ValueError("ESCO_DISCONNECTED_TREE")

    def lca_distance(self, skill_or_uri_a: str, skill_or_uri_b: str) -> int:
        node_a = self.resolve_token(skill_or_uri_a)
        node_b = self.resolve_token(skill_or_uri_b)
        if node_a is None or node_b is None:
            raise KeyError(f"ESCO_SKILL_NOT_FOUND: ({skill_or_uri_a!r}, {skill_or_uri_b!r})")
        common = self.lca(node_a.uri, node_b.uri)
        return node_a.depth + node_b.depth - 2 * common.depth

    def taxonomy_coverage(self, taxonomy_tokens: Iterable[str]) -> dict[str, Any]:
        unique = sorted({t.strip().casefold() for t in taxonomy_tokens if t.strip()})
        mapped = [t for t in unique if self.resolve_token(t) is not None]
        unmapped = [t for t in unique if self.resolve_token(t) is None]
        total = len(unique)
        return {
            "total": total,
            "mapped": len(mapped),
            "unmapped": unmapped,
            "coverage_ratio": round(len(mapped) / total, 4) if total else 1.0,
            "sha256": self.sha256,
            "attribution": ESCO_ATTRIBUTION,
        }
