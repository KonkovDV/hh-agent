"""Адаптеры отправки: HITLAssistedSubmitter (режим MVP по умолчанию) и OfficialApiSubmitter."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from hh_agent.domain.errors import HumanInterventionRequired
from hh_agent.domain.models import ApplicationDraft, JudgeReport, Vacancy
from hh_agent.safety.prompt_guard import safe_artifact_path, safe_slug
from hh_agent.safety.url_guard import sanitize_external_action_url

_MD_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def _sanitize_md_inline(text: str) -> str:
    """Нейтрализует управляющие символы, переводы строк и сырые HTML-теги в Markdown-карточке."""
    cleaned = _MD_CTRL_RE.sub(" ", text)
    return cleaned.replace("<", "&lt;").replace(">", "&gt;").strip()


class HITLAssistedSubmitter:
    """Формирует пакет отклика (Markdown + JSON) в outputs/review_queue/ для ревью человеком."""

    requires_manual_submission = True

    def __init__(self, review_dir: str | Path) -> None:
        self.review_dir = Path(review_dir)
        self.review_dir.mkdir(parents=True, exist_ok=True)

    def prepare_or_submit(
        self,
        vacancy: Vacancy,
        draft: ApplicationDraft,
        judge_report: JudgeReport,
        approve: bool = False,
    ) -> tuple[bool, str | None]:
        with self.stage_review(vacancy, draft, judge_report) as (path, publish):
            publish()
        return False, path

    @contextmanager
    def stage_review(
        self, vacancy: Vacancy, draft: ApplicationDraft, judge_report: JudgeReport
    ) -> Iterator[tuple[str, Callable[[], None]]]:
        """Сохраняет прежнюю пару файлов до успешного завершения транзакции вызывающего кода."""
        documents = self._documents(vacancy, draft, judge_report)
        with tempfile.TemporaryDirectory(prefix=".review-", dir=self.review_dir) as directory:
            work = Path(directory)
            for path, content in documents.items():
                with (work / path.name).open("w", encoding="utf-8", newline="\n") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())

            published: list[tuple[Path, Path | None]] = []

            def publish() -> None:
                for path in documents:
                    backup = work / (path.name + ".bak") if path.exists() else None
                    if backup is not None:
                        shutil.copyfile(path, backup)
                    os.replace(work / path.name, path)
                    published.append((path, backup))

            try:
                yield str(next(iter(documents))), publish
            except BaseException:
                for path, backup in reversed(published):
                    if backup is None:
                        path.unlink(missing_ok=True)
                    else:
                        os.replace(backup, path)
                raise

    def _documents(
        self, vacancy: Vacancy, draft: ApplicationDraft, judge_report: JudgeReport
    ) -> dict[Path, str]:
        vid = safe_slug(vacancy.vacancy_id, "vacancy_id")
        rid = safe_slug(draft.resume_id, "resume_id")
        md_path = safe_artifact_path(self.review_dir, f"{vid}_{rid}.md")
        json_path = safe_artifact_path(self.review_dir, f"{vid}_{rid}.json")
        safe_ext_url = sanitize_external_action_url(vacancy.response_url)

        criteria_lines = []
        for ev in judge_report.evaluations:
            quote = f' — цитата: «{ev.verbatim_quote}»' if ev.verbatim_quote else ""
            flags = f" [флаги: {', '.join(ev.rubric_flags)}]" if ev.rubric_flags else ""
            criteria_lines.append(
                f"- **{ev.verdict.value.upper()}** (`{'обяз.' if ev.is_mandatory else 'желат.'}`): {ev.criterion_text}{quote}{flags}"
            )

        gap_lines = [
            f"- **{g['criterion_text']}** → вероятный вопрос ИИ-чата: _{g['likely_question']}_ (факты: `{g['suggested_fact_ids']}`)"
            for g in draft.proactive_chat_qa
        ]

        not_checked_lines = [f"- `{item}`" for item in judge_report.not_checked]
        sources = [
            f"- {_sanitize_md_inline(', '.join(item.criteria))} — "
            f"{_sanitize_md_inline(item.fact_id)} ({item.verification_status})"
            for item in draft.evidence
        ]

        md_content = "\n".join(
            [
                f"# Карточка отклика: {_sanitize_md_inline(vacancy.title)}",
                "",
                f"- **Вакансия:** [{vacancy.hh_url}]({vacancy.hh_url})",
                f"- **Компания:** {_sanitize_md_inline(vacancy.employer_name)} (`{_sanitize_md_inline(vacancy.employer_id)}`)",
                f"- **Локация / формат:** {_sanitize_md_inline(vacancy.area)} / `{_sanitize_md_inline(vacancy.work_format)}`",
                f"- **Выбранное резюме:** `{draft.resume_id}`",
                f"- **Итоговый балл Mirror Judge:** `{format(judge_report.deterministic_score, '.2f') if judge_report.deterministic_score is not None else 'нет оценки'}` (`{judge_report.bucket.value}`, verification_lift=`+{judge_report.verification_lift:.2f}`)",
                f"- **Саммари (≤50 слов):** {judge_report.summary_50_words}",
                f"- **Anti-Slop проверка:** `{'PASSED' if draft.lint_result.passed else 'FAILED'}` (длина={draft.lint_result.char_count}, overlap4={draft.lint_result.jd_overlap_ratio:.2f})",
                *( [f"- **Внешняя ссылка:** {safe_ext_url}"] if safe_ext_url else [] ),
                "",
                "## Требования вакансии",
                *criteria_lines,
                "",
                "## Черновик сопроводительного письма",
                "",
                draft.cover_letter,
                "",
                "## Факты в письме",
                "В порядке появления. Тип источника указан в профиле и отдельно не проверялся.",
                "",
                *sources,
                "",
                "## Возможные вопросы работодателя",
                *(gap_lines if gap_lines else ["- Явных пробелов уровня `partially` не обнаружено."]),
                "",
                "## Что осталось проверить",
                *(not_checked_lines if not_checked_lines else ["- Нет дополнительных замечаний."]),
                "",
                "## Следующий шаг",
                "1. Проверьте факты и одобрите черновик в очереди.",
                f"2. Для настоящей вакансии отправьте отклик вручную с резюме `{draft.resume_id}`.",
                "3. После отправки подтвердите её в той же очереди.",
                "",
            ]
        )

        json_payload = {
            "vacancy_id": vacancy.vacancy_id,
            "hh_url": vacancy.hh_url,
            "employer_id": vacancy.employer_id,
            "employer_name": vacancy.employer_name,
            "resume_id": draft.resume_id,
            "judge_score": judge_report.deterministic_score,
            "verification_lift": judge_report.verification_lift,
            "bucket": judge_report.bucket.value,
            "cutoff_failed": judge_report.cutoff_failed,
            "rubric_warnings": judge_report.rubric_warnings,
            "not_checked": judge_report.not_checked,
            "cover_letter": draft.cover_letter,
            "cited_fact_ids": draft.cited_fact_ids,
            "evidence": [asdict(item) for item in draft.evidence],
            "lint_passed": draft.lint_result.passed,
            "lint_issues": draft.lint_result.issues,
            "proactive_chat_qa": draft.proactive_chat_qa,
            "submitted_by_human": False,
        }

        return {
            md_path: md_content,
            json_path: json.dumps(json_payload, ensure_ascii=False, indent=2),
        }


class OfficialApiSubmitter:
    """Адаптер для аккредитованных OAuth 2.0 интеграций `POST https://api.hh.ru/negotiations`.

    По умолчанию (`enable_official_submit=False`) или без токена немедленно просит
    переключиться в HITL-режим. При явном opt-in с действующим OAuth-токеном вызывает
    документированный `OfficialHHApiClient.submit_negotiation(...)` с fail-closed остановкой
    на любых 403/CAPTCHA/test_required/сетевых обрывах.
    """

    def __init__(
        self,
        access_token: str | None = None,
        *,
        client: Any | None = None,
        enable_official_submit: bool = False,
    ) -> None:
        self.access_token = access_token
        self.client = client
        self.enable_official_submit = enable_official_submit

    def prepare_or_submit(
        self,
        vacancy: Vacancy,
        draft: ApplicationDraft,
        judge_report: JudgeReport,
        approve: bool = False,
    ) -> tuple[bool, str | None]:
        _ = judge_report
        token = self.access_token or (getattr(self.client, "access_token", None) if self.client is not None else None)
        if not self.enable_official_submit or not approve or not token:
            raise HumanInterventionRequired(
                reason="APPLICANT_API_RESTRICTED_USE_HITL_MODE",
                vacancy_id=vacancy.vacancy_id,
                action_url=vacancy.hh_url,
                details={"has_token": bool(token), "official_submit_enabled": self.enable_official_submit},
            )
        from .hh_api_adapter import OfficialHHApiClient

        api_client = self.client if self.client is not None else OfficialHHApiClient(access_token=token)
        api_client.submit_negotiation(vacancy.vacancy_id, draft.resume_id, draft.cover_letter)
        return True, f"hh_api:{vacancy.vacancy_id}"
