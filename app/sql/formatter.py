"""Подготовка параметров и подстановка их в шаблон.

Значения пользователя НИКОГДА не вставляются в текст запроса: плейсхолдер
{{date_from}} превращается в %(date_from)s, а само значение уходит в psycopg2
отдельно (bind-параметры).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

import sqlparse

from app.sql.safety import validate_query
from app.sql.template_loader import (
    ALLOWED_PLACEHOLDERS,
    PLACEHOLDER_RE,
    QueryTemplate,
    TemplateError,
)


def build_params(
    hub_ids: Iterable[int],
    date_from: date,
    date_to: date,
    *,
    max_days: int = 366,
) -> dict[str, Any]:
    """Проверяет ввод пользователя и собирает словарь параметров."""
    for label, value in (("date_from", date_from), ("date_to", date_to)):
        # datetime - подкласс date, но время нам не нужно
        if not isinstance(value, date) or isinstance(value, datetime):
            raise ValueError(f"{label} должна быть датой (datetime.date)")
    if date_from > date_to:
        raise ValueError("Дата начала позже даты окончания")
    days = (date_to - date_from).days + 1  # границы включены
    if days > max_days:
        raise ValueError(f"Период {days} дн. превышает лимит {max_days} дн.")

    ids = list(hub_ids)
    if not ids:
        raise ValueError("Не выбран ни один хаб")
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError("Идентификаторы хабов должны быть целыми числами")

    return {
        "hub_ids": sorted(set(ids)),  # стабильный порядок, без дублей
        "date_from": date_from,
        "date_to": date_to,
    }


def format_template(template: QueryTemplate, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """{{name}} -> %(name)s. Возвращает (sql, только использованные параметры).

    Комментарии отбрасываются до подстановки: плейсхолдер в комментарии
    не должен считаться использованием параметра. Литеральные символы % в SQL
    экранируются в %% (psycopg2 превращает их обратно), поэтому шаблоны могут
    использовать LIKE '%...%' и оператор %.
    """
    body = sqlparse.format(template.sql, strip_comments=True)
    used: set[str] = set()
    parts: list[str] = []
    pos = 0
    for match in PLACEHOLDER_RE.finditer(body):
        name = match.group(1)
        if name not in ALLOWED_PLACEHOLDERS:
            raise TemplateError(f"{template.name}: неизвестный плейсхолдер {name}")
        used.add(name)
        parts.append(body[pos:match.start()].replace("%", "%%"))
        parts.append(f"%({name})s")
        pos = match.end()
    parts.append(body[pos:].replace("%", "%%"))
    sql = "".join(parts)

    missing = used - params.keys()
    if missing:
        raise TemplateError(f"{template.name}: не переданы параметры {sorted(missing)}")
    return sql, {k: params[k] for k in used}


def check_template(template: QueryTemplate) -> tuple[str, ...]:
    """Прогоняет шаблон через SQL-safety на тестовых параметрах.

    Возвращает список нарушений (пустой = шаблон безопасен).
    """
    params = build_params([1], date(2024, 1, 1), date(2024, 1, 2))
    sql, _ = format_template(template, params)
    return validate_query(sql).violations
