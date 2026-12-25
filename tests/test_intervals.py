import random
from datetime import date, datetime, timedelta

import pytest

from app.cache.intervals import (
    Interval, clip_end, intersect_all, is_covered, merge_intervals, subtract,
)

D = lambda n: date(2024, 1, 1) + timedelta(days=n - 1)  # D(1) = 1 января
I = lambda a, b: Interval(D(a), D(b))


def test_interval_validation():
    with pytest.raises(ValueError):
        Interval(D(5), D(1))
    with pytest.raises(TypeError):
        Interval("2024-01-01", D(2))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Interval(datetime(2024, 1, 1), D(2))  # type: ignore[arg-type]


def test_days_inclusive_and_contains():
    assert I(1, 1).days == 1
    assert I(1, 5).days == 5
    assert D(1) in I(1, 5) and D(5) in I(1, 5) and D(6) not in I(1, 5)


# ---- merge ----------------------------------------------------------------
@pytest.mark.parametrize("given,expected", [
    ([], []),
    ([I(1, 5)], [I(1, 5)]),
    ([I(1, 5), I(6, 9)], [I(1, 9)]),                # соседние: между ними нет свободных дней
    ([I(1, 5), I(7, 9)], [I(1, 5), I(7, 9)]),       # день 6 свободен - не склеиваем
    ([I(1, 5), I(5, 9)], [I(1, 9)]),                # общая граница
    ([I(1, 10), I(3, 4)], [I(1, 10)]),              # вложенный
    ([I(3, 4), I(1, 10)], [I(1, 10)]),              # вложенный, обратный порядок
    ([I(7, 9), I(1, 2), I(3, 6)], [I(1, 9)]),       # неотсортированные, цепочка
    ([I(1, 3), I(1, 3)], [I(1, 3)]),                # дубликаты
    ([I(1, 1), I(2, 2), I(3, 3)], [I(1, 3)]),       # однодневные
])
def test_merge(given, expected):
    assert merge_intervals(given) == expected


def test_merge_does_not_mutate_input():
    src = [I(6, 9), I(1, 5)]
    merge_intervals(src)
    assert src == [I(6, 9), I(1, 5)]


# ---- subtract -------------------------------------------------------------
@pytest.mark.parametrize("requested,covered,expected", [
    (I(1, 10), [], [I(1, 10)]),
    (I(1, 10), [I(1, 10)], []),
    (I(3, 5), [I(1, 10)], []),                       # покрытие шире запроса
    (I(1, 10), [I(1, 4)], [I(5, 10)]),               # догрузка справа (соседний период)
    (I(1, 10), [I(7, 10)], [I(1, 6)]),               # догрузка слева
    (I(1, 10), [I(4, 6)], [I(1, 3), I(7, 10)]),      # дыра с обеих сторон
    (I(1, 10), [I(2, 3), I(6, 7)], [I(1, 1), I(4, 5), I(8, 10)]),
    (I(5, 10), [I(1, 4)], [I(5, 10)]),               # покрытие рядом, но не внутри
    (I(5, 10), [I(1, 5)], [I(6, 10)]),               # покрыт ровно первый день
    (I(1, 10), [I(10, 20)], [I(1, 9)]),              # покрыт ровно последний день
    (I(1, 10), [I(11, 20)], [I(1, 10)]),             # покрытие правее
    (I(11, 20), [I(1, 10)], [I(11, 20)]),            # покрытие левее, граница в 1 день
    (I(1, 1), [I(1, 1)], []),
    (I(1, 1), [], [I(1, 1)]),
    (I(1, 10), [I(1, 3), I(4, 6)], [I(7, 10)]),      # соседние покрытия склеиваются
])
def test_subtract(requested, covered, expected):
    assert subtract(requested, covered) == expected


def test_is_covered_and_intersect():
    assert is_covered(I(2, 4), [I(1, 3), I(4, 6)])
    assert not is_covered(I(2, 7), [I(1, 3), I(4, 6)])
    assert intersect_all(I(2, 8), [I(1, 3), I(6, 20)]) == [I(2, 3), I(6, 8)]
    assert intersect_all(I(1, 3), [I(5, 6)]) == []


def test_clip_end():
    assert clip_end(I(1, 10), D(5)) == I(1, 5)
    assert clip_end(I(1, 10), D(20)) == I(1, 10)
    assert clip_end(I(6, 10), D(5)) is None
    assert clip_end(I(5, 10), D(5)) == I(5, 5)


def test_no_overflow_on_extreme_dates():
    top = Interval(date.max - timedelta(days=2), date.max)
    assert subtract(top, [Interval(date.max - timedelta(days=5), date.max)]) == []
    assert merge_intervals([top, Interval(date.max - timedelta(days=9), date.max - timedelta(days=3))])


# ---- сверка с «наивной» моделью (ловит off-by-one) -------------------------
def _days(ivs):
    return {iv.start + timedelta(days=i) for iv in ivs for i in range((iv.end - iv.start).days + 1)}


def _random_interval(rng, lo=1, hi=40):
    a = rng.randint(lo, hi)
    return I(a, rng.randint(a, hi))


def test_against_set_model():
    rng = random.Random(12345)
    for _ in range(3000):
        requested = _random_interval(rng)
        covered = [_random_interval(rng) for _ in range(rng.randint(0, 5))]
        req_days, cov_days = _days([requested]), _days(covered)

        gaps = subtract(requested, covered)
        assert _days(gaps) == req_days - cov_days                  # дыры = запрошено минус покрыто
        assert _days(intersect_all(requested, covered)) == req_days & cov_days
        assert gaps == merge_intervals(gaps)                       # дыры не соседствуют друг с другом
        assert is_covered(requested, covered) == (not (req_days - cov_days))

        merged = merge_intervals(covered)
        assert _days(merged) == cov_days                           # объединение не теряет и не добавляет дни
        for a, b in zip(merged, merged[1:]):
            assert (b.start - a.end).days >= 2                     # между результатами есть свободный день
