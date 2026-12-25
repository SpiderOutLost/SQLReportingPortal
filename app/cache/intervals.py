"""Арифметика интервалов дат. Чистая логика: без БД, диска и Streamlit.

Интервал ВКЛЮЧАЕТ обе границы: [1 янв, 5 янв] - это 5 дней. Соседние интервалы
[1, 5] и [6, 9] дают [1, 9], потому что между ними нет пропущенных дней.
Дни идут подряд, поэтому "соседними" считаются интервалы, между которыми ровно
0 свободных дней (разница между концом и началом следующего равна 1).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True, order=True)
class Interval:
    start: date
    end: date
    #проверка на соответствие данных
    def __post_init__(self) -> None:
        for label, value in (("start", self.start), ("end", self.end)):
            # datetime - подкласс date, но время нам не нужно
            if not isinstance(value, date) or isinstance(value, datetime):
                raise TypeError(f"Interval.{label} должна быть datetime.date, получено {value!r}")
        if self.start > self.end:
            raise ValueError(f"Начало интервала позже конца: {self.start} > {self.end}")

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def __contains__(self, day: date) -> bool:
        return self.start <= day <= self.end

    def __str__(self) -> str:
        return f"{self.start}..{self.end}"


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Объединяет пересекающиеся и соседние интервалы. Результат отсортирован."""
    merged: list[Interval] = []
    for iv in sorted(intervals):
        # разность дат, а не end + 1 день: так нет переполнения на date.max
        if merged and (iv.start - merged[-1].end).days <= 1:
            if iv.end > merged[-1].end:
                merged[-1] = Interval(merged[-1].start, iv.end)
        else:
            merged.append(iv)
    return merged

def subtract(requested: Interval, covered: Iterable[Interval]) -> list[Interval]:
    """Недостающие части requested: то, что не покрыто интервалами covered."""
    gaps: list[Interval] = []
    cursor = requested.start  # первый день, про который ещё не знаем, покрыт ли он
    for c in merge_intervals(covered):
        if c.end < cursor:
            continue  # целиком левее
        if c.start > requested.end:
            break  # целиком правее (список отсортирован, дальше тоже правее)
        if c.start > cursor:
            gaps.append(Interval(cursor, c.start - ONE_DAY))
        if c.end >= requested.end:
            return gaps  # покрытие дошло до конца запрошенного
        cursor = c.end + ONE_DAY
    gaps.append(Interval(cursor, requested.end))
    return gaps


def intersect_all(requested: Interval, covered: Iterable[Interval]) -> list[Interval]:
    """Покрытые части requested (то, что можно взять из кэша)."""
    parts = []
    for c in merge_intervals(covered):
        start, end = max(c.start, requested.start), min(c.end, requested.end)
        if start <= end:
            parts.append(Interval(start, end))
    return parts


def is_covered(requested: Interval, covered: Iterable[Interval]) -> bool:
    return not subtract(requested, covered)


def clip_end(interval: Interval, last_day: date) -> Optional[Interval]:
    """Обрезает интервал справа по last_day. None, если ничего не осталось."""
    if interval.start > last_day:
        return None
    return Interval(interval.start, min(interval.end, last_day))
