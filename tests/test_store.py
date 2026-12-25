import os
import threading
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest

from app.cache.intervals import Interval
from app.cache.store import CacheError, CacheStore
from tests.helpers import full_template, inc_template, make_master, same_frame

TODAY = date(2024, 3, 1)           # fresh_days=2 -> horizon 28 февраля
D = lambda m, d: date(2024, m, d)
I = lambda a, b: Interval(a, b)


@pytest.fixture
def store(tmp_path):
    return CacheStore(tmp_path / "cache", fresh_days=2, today_fn=lambda: TODAY)


@pytest.fixture
def master():
    return make_master(hubs=(1, 2), days=60)  # 1 янв .. 29 фев


def hub_rows(master, hub, a, b):
    m = master
    return m[(m.hub_id == hub) & (m.metric_date >= a) & (m.metric_date <= b)].reset_index(drop=True)


def test_horizon(store):
    assert store.horizon == D(2, 28)


def test_roundtrip_preserves_types(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 10))
    store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    got = store.read(t, 1, iv)
    assert len(got) == 10
    assert isinstance(got.loc[0, "metric_date"], date)           # date остаётся date, не Timestamp
    assert got.loc[0, "revenue"] == Decimal("10.50")             # Decimal остаётся Decimal
    same_frame(got, hub_rows(master, 1, iv.start, iv.end))


def test_coverage_merges_adjacent_and_read_slices(store, master):
    t = inc_template()
    store.append(t, 1, hub_rows(master, 1, D(1, 1), D(1, 5)), I(D(1, 1), D(1, 5)))
    store.append(t, 1, hub_rows(master, 1, D(1, 6), D(1, 9)), I(D(1, 6), D(1, 9)))
    assert store.coverage(t, 1) == [I(D(1, 1), D(1, 9))]          # соседние склеились
    store.append(t, 1, hub_rows(master, 1, D(1, 20), D(1, 22)), I(D(1, 20), D(1, 22)))
    assert store.coverage(t, 1) == [I(D(1, 1), D(1, 9)), I(D(1, 20), D(1, 22))]
    part = store.read(t, 1, I(D(1, 3), D(1, 7)))
    assert list(part["metric_date"]) == [D(1, d) for d in range(3, 8)]


def test_hubs_are_independent(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 5))
    store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    assert store.coverage(t, 2) == []
    assert store.read(t, 2, iv).empty


def test_reappend_replaces_not_duplicates(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 10))
    rows = hub_rows(master, 1, iv.start, iv.end)
    store.append(t, 1, rows, iv)
    store.append(t, 1, rows, I(D(1, 5), D(1, 10)))               # пересечение
    store.append(t, 1, rows, iv)                                 # полный повтор
    assert len(store.read(t, 1, iv)) == 10


def test_replace_semantics_updates_changed_values(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 3))
    rows = hub_rows(master, 1, iv.start, iv.end)
    store.append(t, 1, rows, iv)
    changed = rows.copy()
    changed["orders"] = 999
    store.append(t, 1, changed, iv)
    assert set(store.read(t, 1, iv)["orders"]) == {999}


def test_empty_result_still_marks_covered(store):
    t = inc_template()
    iv = I(D(1, 1), D(1, 10))
    empty = pd.DataFrame(columns=["hub_id", "metric_date", "orders", "revenue"])
    store.append(t, 7, empty, iv)
    assert store.coverage(t, 7) == [iv]                           # «данных нет» != «не загружали»
    got = store.read(t, 7, iv)
    assert got.empty and list(got.columns) == list(empty.columns)


def test_fresh_days_are_not_cached(store, master):
    t = inc_template()
    iv = I(D(2, 20), D(2, 29))                                    # 29 февраля свежий (horizon = 28)
    cover = store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    assert cover == I(D(2, 20), D(2, 28))
    assert store.coverage(t, 1) == [I(D(2, 20), D(2, 28))]
    assert D(2, 29) not in set(store.read(t, 1, iv)["metric_date"])


def test_fully_fresh_interval_is_not_stored(store, master):
    t = inc_template()
    iv = I(D(2, 29), D(2, 29))
    assert store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv) is None
    assert store.coverage(t, 1) == [] and store.list_entries() == []


def test_changed_template_invalidates_cache(store, master):
    iv = I(D(1, 1), D(1, 5))
    old = inc_template()
    store.append(old, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    new = inc_template(sql=old.sql + " ORDER BY 1")               # SQL изменился
    assert store.coverage(new, 1) == []
    assert store.read(new, 1, iv).empty
    store.append(new, 1, hub_rows(master, 1, iv.start, iv.end).head(2), iv)
    assert len(store.read(new, 1, iv)) == 2                       # старые 5 строк не просочились


def test_default_fresh_days_is_one(tmp_path):
    store = CacheStore(tmp_path, today_fn=lambda: TODAY)
    assert store.horizon == date(2024, 2, 29)  # вчера при TODAY = 1 марта


def test_corrupt_parquet_raises_and_invalidates(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 5))
    store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    (store._root / t.name / "hub_1.parquet").write_bytes(b"not a parquet")
    with pytest.raises(CacheError):
        store.read(t, 1, iv)
    assert store.coverage(t, 1) == []


def test_corrupt_meta_is_treated_as_empty(store, master):
    t = inc_template()
    iv = I(D(1, 1), D(1, 5))
    store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)
    (store._root / t.name / "hub_1.json").write_text("{ not json", encoding="utf-8")
    assert store.coverage(t, 1) == []


def test_missing_date_column_raises(store):
    with pytest.raises(CacheError):
        store.append(inc_template(), 1, pd.DataFrame({"hub_id": [1]}), I(D(1, 1), D(1, 1)))


def test_failed_write_keeps_old_data_and_leaves_no_tmp(store, master, monkeypatch):
    t = inc_template()
    iv = I(D(1, 1), D(1, 5))
    store.append(t, 1, hub_rows(master, 1, iv.start, iv.end), iv)

    def boom(*a, **k):
        raise OSError("диск отвалился")

    monkeypatch.setattr("app.cache.store.os.replace", boom)
    with pytest.raises(OSError):
        store.append(t, 1, hub_rows(master, 1, D(1, 6), D(1, 9)), I(D(1, 6), D(1, 9)))
    monkeypatch.undo()

    assert store.coverage(t, 1) == [iv]                           # покрытие прежнее
    assert len(store.read(t, 1, iv)) == 5                         # данные целы
    assert list((store._root / t.name).glob("*.tmp")) == []       # временных файлов нет


def test_concurrent_appends_to_same_key(store, master):
    t = inc_template()
    days = [D(1, d) for d in range(1, 21)]
    errors = []

    def work(day):
        try:
            iv = I(day, day)
            store.append(t, 1, hub_rows(master, 1, day, day), iv)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(d,)) for d in days]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert not errors
    assert store.coverage(t, 1) == [I(D(1, 1), D(1, 20))]
    assert len(store.read(t, 1, I(D(1, 1), D(1, 20)))) == 20      # ни одно обновление не потеряно


def test_locked_is_reentrant_and_ordered(store):
    t = inc_template()
    with store.locked(store.entry_key(t, 1), store.entry_key(t, 2)):
        with store.locked(store.entry_key(t, 2), store.entry_key(t, 1)):  # другой порядок, тот же поток
            pass


# ---- full ---------------------------------------------------------------
def test_full_roundtrip_and_key_sensitivity(store, master):
    t = full_template()
    iv = I(D(1, 1), D(1, 10))
    df = master.head(5)
    assert store.get_full(t, [1, 2], iv) is None
    assert store.put_full(t, [1, 2], iv, df) is True
    same_frame(store.get_full(t, [2, 1], iv), df)                 # порядок хабов не важен
    assert store.get_full(t, [1], iv) is None                     # другой набор хабов
    assert store.get_full(t, [1, 2], I(D(1, 1), D(1, 11))) is None  # другой период
    assert store.get_full(full_template(sql=t.sql + " "), [1, 2], iv) is None  # другой SQL


def test_full_with_fresh_days_is_not_cached(store, master):
    t = full_template()
    assert store.put_full(t, [1], I(D(2, 20), D(2, 29)), master.head(3)) is False
    assert store.get_full(t, [1], I(D(2, 20), D(2, 29))) is None


def test_full_empty_result_is_cached(store):
    t = full_template()
    iv = I(D(1, 1), D(1, 3))
    empty = pd.DataFrame(columns=["hub_id", "metric_date"])
    assert store.put_full(t, [1], iv, empty)
    got = store.get_full(t, [1], iv)
    assert got is not None and got.empty


# ---- сервис -------------------------------------------------------------
def test_list_invalidate_clear(store, master):
    t1, t2 = inc_template("a"), inc_template("b")
    iv = I(D(1, 1), D(1, 5))
    for t in (t1, t2):
        for hub in (1, 2):
            store.append(t, hub, hub_rows(master, hub, iv.start, iv.end), iv)
    store.put_full(full_template("c"), [1], iv, master.head(2))
    entries = store.list_entries()
    assert len(entries) == 5
    assert {e["template"] for e in entries} == {"a", "b", "c"}
    assert all(e["size_bytes"] > 0 for e in entries)

    store.invalidate("a", hub_id=1)
    assert store.coverage(t1, 1) == [] and store.coverage(t1, 2) == [iv]
    store.invalidate("a")
    assert store.coverage(t1, 2) == [] and store.coverage(t2, 1) == [iv]
    store.invalidate()                                            # всё
    assert store.list_entries() == []
    with pytest.raises(ValueError):
        store.invalidate(hub_id=1)


def test_negative_fresh_days_rejected(tmp_path):
    with pytest.raises(ValueError):
        CacheStore(tmp_path, fresh_days=-1)
