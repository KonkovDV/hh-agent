"""Сравнение этапов поиска и планирование встреч по введённым пользователем данным."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from .calibration import wilson_interval

STAGES = {"hr": "Рекрутер", "technical": "Техническое интервью", "manager": "Руководитель", "offer": "Условия оффера"}
NOTE_FIELDS = ("pay", "tasks", "team", "impression", "clarify")
STEPS = (
    ("impressions", "opens", "Открытия после показа", "Проверьте название роли, видимость и первые строки резюме."),
    ("opens", "inbound", "Приглашения после открытия", "Сопоставьте условия и примеры опыта с целевой ролью."),
    ("sent", "replies", "Ответы на ваши отклики", "Проверьте требования, давность объявления и срок ожидания ответа."),
    ("interviews", "offers", "Предложения после интервью", "Сравните заметки и повторите вопрос, вызвавший затруднение."),
)


def compare_stages(samples: list[Any]) -> list[dict[str, Any]]:
    """Доли двух сопоставимых групп. Не смешиваем входящий поток и отклики."""
    if not isinstance(samples, list) or len(samples) != 2:
        raise ValueError("Нужны две группы данных.")
    rows = []
    for start, end, label, hint in STEPS:
        estimates: list[dict[str, Any] | None] = []
        for sample in samples:
            if not isinstance(sample, dict):
                raise ValueError("Проверьте счётчики.")
            total, count = sample.get(start), sample.get(end)
            for n in (total, count):
                if n is not None and (type(n) is not int or not 0 <= n <= 1_000_000_000):
                    raise ValueError("Введите целые числа от 0 до миллиарда.")
            if total is not None and count is not None and count > total:
                raise ValueError(f"«{label}» — второй счётчик больше первого. Сверьте группы и периоды.")
            if not total or count is None:
                estimates.append(None)
            else:
                estimates.append({"rate": count / total, "interval": wilson_interval(count, total)})
        a, b = estimates
        delta = round((b["rate"] - a["rate"]) * 100, 3) if a and b else None
        rows.append({"label": label, "samples": estimates, "delta_pp": delta, "hint": hint})
    return rows


def meeting_values(body: dict[str, Any]) -> dict[str, Any]:
    stage = body.get("stage")
    minutes = body.get("minutes")
    if not isinstance(stage, str) or stage not in STAGES:
        raise ValueError("Выберите этап встречи.")
    if type(minutes) is not int or not 5 <= minutes <= 480:
        raise ValueError("Длительность встречи должна составлять от 5 до 480 минут.")
    try:
        start = datetime.fromisoformat(str(body.get("start", "")))
        if start.tzinfo is None or not 1971 <= start.year <= 9998:
            raise ValueError
    except ValueError:
        raise ValueError("Укажите время встречи с часовым поясом.") from None
    data: dict[str, Any] = {"stage": stage, "start": start.astimezone(UTC).isoformat(), "minutes": minutes}
    for key in NOTE_FIELDS:
        value = body.get(key, "")
        if not isinstance(value, str) or len(value) > 1000:
            raise ValueError("Для каждого поля доступно до 1000 символов.")
        data[key] = value.strip()
    return data


def mark_overlaps(items: list[dict[str, Any]]) -> None:
    """Полуоткрытые интервалы. Подсвечиваем и вложенные встречи, и внешнюю."""
    active = None
    last_end = None
    for item in sorted(items, key=lambda m: m["start"]):
        start = datetime.fromisoformat(item["start"])
        end = start + timedelta(minutes=item["minutes"])
        item["overlap"] = False
        if last_end is not None and start < last_end and active is not None:
            active["overlap"] = item["overlap"] = True
        if last_end is None or end > last_end:
            active, last_end = item, end


def calendar_entry(item: dict[str, Any], now: datetime) -> str:
    """Только время и этап. Пользовательский текст в календарь не попадает."""
    start = datetime.fromisoformat(item["start"])
    end = start + timedelta(minutes=item["minutes"])
    uid = int(item["id"])
    token = bytes.fromhex(item["uid"])
    if len(token) != 12:
        raise ValueError("Некорректный код встречи.")
    if not 0 < uid < 2**63:
        raise ValueError("Некорректный номер встречи.")
    stamp = "%Y%m%dT%H%M%SZ"
    return "\r\n".join((
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//hh-agent//Interviews//RU", "BEGIN:VEVENT",
        f"UID:{uid}-{token.hex()}@hh-agent.local", f"DTSTAMP:{now.astimezone(UTC):{stamp}}",
        f"DTSTART:{start.astimezone(UTC):{stamp}}", f"DTEND:{end.astimezone(UTC):{stamp}}",
        f"SEQUENCE:{int(item['revision'])}", f"SUMMARY:{STAGES[item['stage']]}", "CLASS:PRIVATE",
        "END:VEVENT", "END:VCALENDAR", "",
    ))
