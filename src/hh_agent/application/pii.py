"""PIIRedactor: обезличивание персональных данных до отправки во внешние LLM (152-ФЗ)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from hh_agent.domain.models import CandidateProfile

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_ID_CHAR = r"A-Za-zА-Яа-яЁё0-9_"
PHONE_RE = re.compile(
    rf"(?<![{_ID_CHAR}])(?<![{_ID_CHAR}]-)(?![78]\s+\d{{4}}-\d{{2}}-\d{{2}})(?:\+7|8|7)(?:[\s\-\(\)]*\d){{10}}(?![{_ID_CHAR}])"
)
INTL_PHONE_RE = re.compile(rf"(?<![{_ID_CHAR}])\+\d{{1,3}}(?:[\s().\-]*\d){{8,14}}(?![{_ID_CHAR}])")
TELEGRAM_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z][A-Za-z0-9_]{4,31}\b")
TG_LINK_RE = re.compile(
    r"(?<![\w@.-])(?:https?://)?(?:www\.)?(?:(?:t\.me|telegram\.me|github\.com|gitlab\.com|"
    r"linkedin\.com|vk\.com)/|(?:[a-z]{1,24}\.)?hh\.ru/resume/|habr\.com/(?:ru|en)/users/)\S+",
    re.IGNORECASE,
)
_NAME_PART = r"[A-ZА-ЯЁ][A-Za-zА-Яа-яёЁ]{1,39}(?:-[A-ZА-ЯЁ][A-Za-zА-Яа-яёЁ]{1,39})?"
_NAME_STOP = (
    r"(?:на|по|из|от|до|для|или|но|не|мы|вы|он|она|они|мой|моя|моё|мое|"
    r"живу|работаю|пишу|ищу|and|or|from|with|for|the|am|is|working|based)\b"
)
CALLED_NAME_RE = re.compile(
    r"(?i:\b(меня\s+зовут|мо[её]\s+имя|my\s+name\s+is))\s+"
    rf"((?i:{_NAME_PART}(?:[ \t]+(?!{_NAME_STOP}){_NAME_PART}){{0,2}}))\b"
)

ANONYMIZATION_DISCLAIMER = (
    "Удаление контактов и имён снижает риск утечки ПДн, но не доказывает отсутствие "
    "косвенных квазиидентификаторов в тексте опыта (152-ФЗ ст. 5 ч. 5)."
)


@dataclass
class RedactionResult:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)


class PIIRedactor:
    """Маскирует ФИО, email, телефон, Telegram-хэндлы и t.me ссылки в токены [PII_*]."""

    def __init__(self, extra_names: list[str] | tuple[str, ...] = ()) -> None:
        self.extra_names = [name.strip() for name in extra_names if name and name.strip()]
        self._extra_name_pattern = self._compile_name_pattern(self.extra_names)

    @staticmethod
    def _compile_name_pattern(names: list[str] | tuple[str, ...]) -> re.Pattern[str] | None:
        candidates: list[str] = []
        for full_name in names:
            clean = full_name.strip()
            if not clean:
                continue
            candidates.append(clean)
            parts = clean.split()
            if len(parts) >= 2:
                candidates.extend(p for p in parts if len(p) >= 3)
        if not candidates:
            return None
        ordered = sorted(set(candidates), key=len, reverse=True)
        return re.compile(rf"(?<!\w)(?:{'|'.join(re.escape(n) for n in ordered)})(?!\w)", re.IGNORECASE)

    def redact(self, text: str, known_names: list[str] | tuple[str, ...] = ()) -> RedactionResult:
        mapping: dict[str, str] = {}
        reverse: dict[str, str] = {}
        counters: dict[str, int] = {}

        def _replace_with_token(kind: str, value: str) -> str:
            if value in reverse:
                return reverse[value]
            counters[kind] = counters.get(kind, 0) + 1
            token = f"[PII_{kind}_{counters[kind]}]"
            mapping[token] = value
            reverse[value] = token
            return token

        redacted = text

        # 1. Явно переданные ФИО (и отдельные имя/фамилия длиной >= 3)
        name_pat = (
            self._compile_name_pattern([*self.extra_names, *known_names])
            if known_names
            else self._extra_name_pattern
        )
        if name_pat is not None:
            def _sub_name(match: re.Match[str]) -> str:
                return _replace_with_token("NAME", match.group(0))
            redacted = name_pat.sub(_sub_name, redacted)

        # 2. Фраза самопредставления, ссылки профилей, email, Telegram и телефоны
        redacted = CALLED_NAME_RE.sub(
            lambda m: f"{m.group(1)} {_replace_with_token('NAME', m.group(2))}",
            redacted,
        )
        redacted = TG_LINK_RE.sub(lambda m: _replace_with_token("URL", m.group(0)), redacted)
        redacted = EMAIL_RE.sub(lambda m: _replace_with_token("EMAIL", m.group(0)), redacted)
        redacted = TELEGRAM_RE.sub(lambda m: _replace_with_token("TG", m.group(0)), redacted)
        redacted = PHONE_RE.sub(lambda m: _replace_with_token("PHONE", m.group(0)), redacted)
        redacted = INTL_PHONE_RE.sub(lambda m: _replace_with_token("PHONE", m.group(0)), redacted)

        return RedactionResult(text=redacted, mapping=mapping)

    @staticmethod
    def restore(text: str, mapping: dict[str, str]) -> str:
        restored = text
        for token, original in mapping.items():
            restored = restored.replace(token, original)
        return restored


def redact_public_fields(data: dict[str, Any], profile: CandidateProfile | None) -> dict[str, Any]:
    """Маскирует контакты и имя, в том числе в заголовках и названиях навыков."""
    redactor = PIIRedactor(extra_names=[profile.full_name] if profile else [])
    contacts = (profile.email, profile.phone, profile.telegram) if profile else ()

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            for contact in contacts:
                if contact.strip():
                    value = value.replace(contact.strip(), "[contact]")
            return redactor.redact(value).text
        if isinstance(value, (list, tuple)):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {k: (v if k == "signatures" else clean(v)) for k, v in value.items()}
        return value

    return {key: (value if key == "signatures" else clean(value)) for key, value in data.items()}
