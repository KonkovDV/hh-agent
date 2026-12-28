"""Допустимый текст письма для заданных фактов, вакансии и подписи."""

from .models import CandidateProfile, LetterEvidence, Vacancy


def render_letter(
    vacancy: Vacancy, profile: CandidateProfile, evidence: tuple[LetterEvidence, ...], style: str
) -> str:
    if not evidence:
        return ""
    name = " ".join(profile.full_name.split())
    if name.casefold() in {"", "кандидат", "candidate", "user", "локальный кандидат", "demo"}:
        name = "[Ваше имя]"
    title = " ".join(vacancy.title.split())
    greeting = f"Здравствуйте!\n\nОткликаюсь на вакансию «{title}»"
    if vacancy.employer_name:
        company = " ".join(vacancy.employer_name.split())
        greeting += f" в компании «{company}»"
    examples = []
    for item in evidence:
        claim = item.exact_claim
        if item.personal_role.strip() and item.personal_role not in claim:
            role = item.personal_role.strip()
            claim += f"\n{role}" if role[:1].isupper() else f"\nМоя роль — {role}"
        examples.append(claim)
    if style == "osint_problem_fit":
        closing = "Какую задачу вы хотели бы решить в первую очередь? Могу подробнее рассказать о похожей работе."
    else:
        closing = "Могу подробнее рассказать о работе над этими задачами. Какие из них сейчас наиболее важны для вашей команды?"
    return "\n\n".join([greeting + ".", *examples, closing, name + "."])
