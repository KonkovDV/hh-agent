"""Медиана времени локальных операций на временной базе. Запускать из корня проекта."""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
import timeit
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hh_agent.application.interview_prep import InterviewPrepEngine  # noqa: E402
from hh_agent.domain.models import ApplicationPolicy, ApplicationRecord, ApplicationState  # noqa: E402
from hh_agent.domain.state_machine import ApplicationStateMachine  # noqa: E402
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies  # noqa: E402
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository  # noqa: E402
from hh_agent.interfaces.web_dashboard import _DashboardRuntime  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=2000)
    args = parser.parse_args()
    if args.size < 1:
        parser.error("--size должно быть положительным")
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    sample = load_vacancies(ROOT / "data/fixtures/sample_vacancies.json")[0]
    prep = InterviewPrepEngine()
    states = (
        ApplicationState.COOLDOWN_DEFERRED, ApplicationState.DISCOVERED,
        ApplicationState.DRAFTED, ApplicationState.AWAITING_APPROVAL, ApplicationState.WITHDRAWN,
    )
    with tempfile.TemporaryDirectory(prefix="hh-local-benchmark-") as temp:
        path = Path(temp) / "test.db"
        dashboard = _DashboardRuntime(policy=ApplicationPolicy(), profile=profile, db_path=path,
                                      review_dir=temp, llm_mode="heuristic")
        with SQLiteStateRepository(path) as repo:
            with repo.transaction():
                for i in range(args.size):
                    vid = f"sample_{i}"
                    repo.upsert_vacancy(replace(sample, vacancy_id=vid))
                    item = ApplicationRecord(vid, sample.employer_id, state=ApplicationState.DISCOVERED)
                    for state in states:
                        event = ApplicationStateMachine.transition(item, state, "SYNTHETIC")
                        repo.commit_transition_atomic(item, event)
            integrity = dashboard.get_state()["integrity"]
            if not (integrity["audit_chain_ok"] and integrity["state_event_consistency_ok"]
                    and integrity["audit_events"] == integrity["merkle_tree_size"] == args.size * len(states)):
                raise RuntimeError("Ошибка подготовки временной базы")
            print(f"Карточек {args.size}, событий {integrity['audit_events']}. Медиана пяти серий, мс на вызов")
            for title, callback, count in (
                ("Сверка состояний", repo.verify_state_event_consistency, 1),
                ("Сборка данных панели", dashboard.get_state, 1),
                ("План собеседования", lambda: prep.build_prep_pack(sample, profile), 15),
            ):
                callback()
                series = timeit.repeat(callback, number=count, repeat=5)
                print(f"{title:24s} {statistics.median(series) * 1000 / count:9.3f}")


if __name__ == "__main__":
    main()
