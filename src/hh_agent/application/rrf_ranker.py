"""BM25CorpusScorer (Okapi BM25) и 4-сигнальный Reciprocal Rank Fusion (RRF, k=60)."""

from __future__ import annotations

import math
from collections import Counter
from datetime import datetime

from hh_agent.domain.models import CandidateProfile, RRFRankedVacancy, Vacancy, utc_now

from .nlp_guard import detect_ghost_job_signals
from .scoring import Tier1HybridScorer, canonicalize_skill_phrase, tokenize_tech


class BM25CorpusScorer:
    """Чистый Okapi BM25 (k1=1.5, b=0.75) на stdlib: IDF автоматически выделяет редкие навыки."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b

    def score_all(self, vacancies: list[Vacancy], query_tokens: set[str]) -> dict[str, float]:
        if not vacancies or not query_tokens:
            return {v.vacancy_id: 0.0 for v in vacancies}

        docs: list[tuple[str, list[str], Counter[str]]] = []
        df: Counter[str] = Counter()
        for v in vacancies:
            toks = tokenize_tech(f"{v.title} {' '.join(v.key_skills)} {v.description}")
            counts = Counter(toks)
            docs.append((v.vacancy_id, toks, counts))
            for tok in counts:
                df[tok] += 1

        n_docs = len(docs)
        avgdl = sum(len(toks) for _, toks, _ in docs) / max(1, n_docs)

        scores: dict[str, float] = {}
        for vid, toks, counts in docs:
            dl = len(toks)
            s = 0.0
            for q in query_tokens:
                tf = counts.get(q, 0)
                if tf == 0:
                    continue
                n_q = df.get(q, 0)
                idf = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))
                denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / max(1e-6, avgdl)))
                s += idf * (tf * (self.k1 + 1.0)) / max(1e-6, denom)
            scores[vid] = round(s, 4)
        return scores


class ReciprocalRankFusionRanker:
    """Объединяет 4 ортогональных сигнала без подгонки масштабов: RRF = sum(w / (k + rank))."""

    def __init__(self, k: int = 60, weights: dict[str, float] | None = None) -> None:
        self.k = k
        self.weights = weights or {
            "bm25": 1.2,
            "skill_role": 1.5,
            "first_wave": 0.6,
            "comp_health": 0.8,
        }
        self._bm25 = BM25CorpusScorer()
        self._tier1 = Tier1HybridScorer()

    def rank(
        self,
        vacancies: list[Vacancy],
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> list[RRFRankedVacancy]:
        if not vacancies:
            return []
        ref = now or utc_now()

        query_tokens: set[str] = set()
        for skill in profile.all_known_skills():
            query_tokens.update(canonicalize_skill_phrase(skill))
        for slot in profile.resume_slots:
            query_tokens.update(tokenize_tech(slot.title))

        bm25_scores = self._bm25.score_all(vacancies, query_tokens)
        tier1_map: dict[str, float] = {}
        fresh_map: dict[str, float] = {}
        comp_health_map: dict[str, float] = {}

        for v in vacancies:
            bd = self._tier1.score(v, profile, now=ref)
            tier1_map[v.vacancy_id] = bd.score
            age_hours = max(0.0, (ref - v.published_at).total_seconds() / 3600.0)
            fresh_map[v.vacancy_id] = math.exp(-age_hours / 48.0)

            ghost_penalty = 0.4 if any(s.startswith("MARKER:") for s in detect_ghost_job_signals(v, ref)) else 0.0
            comp_health_map[v.vacancy_id] = round(bd.salary_score - ghost_penalty, 4)

        channels: dict[str, dict[str, float]] = {
            "bm25": bm25_scores,
            "skill_role": tier1_map,
            "first_wave": fresh_map,
            "comp_health": comp_health_map,
        }

        rank_tables: dict[str, dict[str, int]] = {}
        for ch_name, score_map in channels.items():
            ordered = sorted(vacancies, key=lambda v: (score_map[v.vacancy_id], v.vacancy_id), reverse=True)
            rank_tables[ch_name] = {v.vacancy_id: idx + 1 for idx, v in enumerate(ordered)}

        results: list[RRFRankedVacancy] = []
        for v in vacancies:
            vid = v.vacancy_id
            ranks = {ch: rank_tables[ch][vid] for ch in channels}
            rrf = sum(self.weights.get(ch, 1.0) / (self.k + r) for ch, r in ranks.items())
            results.append(
                RRFRankedVacancy(
                    vacancy_id=vid,
                    title=v.title,
                    rrf_score=round(rrf, 6),
                    ranks=ranks,
                    bm25_score=bm25_scores[vid],
                    tier1_score=tier1_map[vid],
                )
            )
        results.sort(key=lambda item: (item.rrf_score, item.tier1_score), reverse=True)
        return results
