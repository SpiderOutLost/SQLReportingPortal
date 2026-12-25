import threading
from collections import namedtuple
from datetime import date

import pandas as pd
import pytest

from app.cache.intervals import Interval
from app.cache.store import CacheStore
from app.loader.incremental import LoaderError, fetch_from_db, load_template
from app.sql.safety import UnsafeQueryError
from tests.helpers import FakeDB, full_template, inc_template, make_master, same_frame

TODAY = date(2024, 3, 1)   # horizon = 28 февраля; мастер-данные: 1 янв .. 29 фев
D = lambda m, d: date(2024, m, d)


@pytest.fixture
def store(tmp_path):
    return CacheStore(tmp_path / "cache", fresh_days=2, today_fn=lambda: TODAY)


@pytest.fixture
def db():
    return FakeDB(make_master(hubs=(1, 2, 3, 4), days=60))


def load(t, hubs, a, b, store, db, **kw):
    return load_template(t, hubs, a, b, store, fetcher=db, **kw)


# ---- incremental ----------------------------------------------------------
def test_first_load_goes_to_db_once_and_is_correct(store, db):
    r = load(inc_template(), [1, 2], D(1, 1), D(1, 10), store, db)
    assert r.db_queries_count == 1 and r.from_cache_rows == 0 and r.from_db_rows == 20
    same_frame(r.df, db.expected([1, 2], D(1, 1), D(1, 10)))


def test_repeat_request_makes_zero_db_queries(store, db):
    t = inc_template()
    load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    db.calls.clear()
    r = load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    assert db.calls == [] and r.db_queries_count == 0 and r.from_cache_only
    assert r.from_cache_rows == 20 and r.from_db_rows == 0
    same_frame(r.df, db.expected([1, 2], D(1, 1), D(1, 10)))


def test_subperiod_is_served_from_cache(store, db):
    t = inc_template()
    load(t, [1, 2], D(1, 1), D(1, 31), store, db)
    db.calls.clear()
    r = load(t, [1], D(1, 10), D(1, 20), store, db)
    assert db.calls == []
    same_frame(r.df, db.expected([1], D(1, 10), D(1, 20)))


def test_adjacent_period_loads_only_new_days(store, db):
    t = inc_template()
    load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    db.calls.clear()
    r = load(t, [1, 2], D(1, 11), D(1, 20), store, db)
    assert db.calls == [((1, 2), D(1, 11), D(1, 20))]
    assert r.from_cache_rows == 0 and r.from_db_rows == 20


def test_overlapping_period_loads_only_the_difference(store, db):
    t = inc_template()
    load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    db.calls.clear()
    r = load(t, [1, 2], D(1, 6), D(1, 15), store, db)
    assert db.calls == [((1, 2), D(1, 11), D(1, 15))]
    assert r.from_cache_rows == 10 and r.from_db_rows == 10
    same_frame(r.df, db.expected([1, 2], D(1, 6), D(1, 15)))
    # и склеенный кэш теперь покрывает 1..15 одним куском
    assert store.coverage(t, 1) == [Interval(D(1, 1), D(1, 15))]


def test_period_extending_both_sides_makes_two_queries(store, db):
    t = inc_template()
    load(t, [1], D(1, 10), D(1, 20), store, db)
    db.calls.clear()
    r = load(t, [1], D(1, 1), D(1, 30), store, db)
    assert sorted(db.calls) == [((1,), D(1, 1), D(1, 9)), ((1,), D(1, 21), D(1, 30))]
    assert r.db_queries_count == 2
    same_frame(r.df, db.expected([1], D(1, 1), D(1, 30)))


def test_new_hub_loads_only_that_hub(store, db):
    t = inc_template()
    load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    db.calls.clear()
    r = load(t, [1, 2, 3], D(1, 1), D(1, 10), store, db)
    assert db.calls == [((3,), D(1, 1), D(1, 10))]
    same_frame(r.df, db.expected([1, 2, 3], D(1, 1), D(1, 10)))


def test_hubs_with_equal_gaps_share_one_query(store, db):
    r = load(inc_template(), [1, 2, 3, 4], D(1, 1), D(1, 5), store, db)
    assert len(db.calls) == 1 and db.calls[0][0] == (1, 2, 3, 4) and r.db_queries_count == 1


def test_hubs_with_different_gaps_get_separate_queries(store, db):
    t = inc_template()
    load(t, [1], D(1, 1), D(1, 10), store, db)
    load(t, [2], D(1, 5), D(1, 10), store, db)
    db.calls.clear()
    r = load(t, [1, 2], D(1, 1), D(1, 12), store, db)
    assert db.calls == [((1, 2), D(1, 11), D(1, 12)), ((2,), D(1, 1), D(1, 4))]
    assert r.db_queries_count == 2
    same_frame(r.df, db.expected([1, 2], D(1, 1), D(1, 12)))


def test_rows_outside_gap_are_dropped(store, db):
    t = inc_template()
    extra = pd.DataFrame([{"hub_id": 1, "metric_date": D(2, 15), "orders": 999, "revenue": 1}])

    def leaky(sql, params):
        return pd.concat([db(sql, params), extra], ignore_index=True)

    r = load(t, [1], D(1, 1), D(1, 3), store, leaky)
    assert list(r.df["metric_date"]) == [D(1, 1), D(1, 2), D(1, 3)]
    assert len(store.read(t, 1, Interval(D(1, 1), D(1, 3)))) == 3


def test_corrupt_parquet_is_refetched(store, db):
    t = inc_template()
    load(t, [1], D(1, 1), D(1, 5), store, db)
    (store._root / t.name / "hub_1.parquet").write_bytes(b"broken")
    db.calls.clear()
    r = load(t, [1], D(1, 1), D(1, 5), store, db)
    assert db.calls == [((1,), D(1, 1), D(1, 5))] and r.db_queries_count == 1
    same_frame(r.df, db.expected([1], D(1, 1), D(1, 5)))


def test_result_is_sorted_by_hub_and_date(store, db):
    t = inc_template()
    load(t, [3], D(1, 10), D(1, 20), store, db)
    r = load(t, [1, 3], D(1, 1), D(1, 30), store, db)
    keys = list(zip(r.df["hub_id"], r.df["metric_date"]))
    assert keys == sorted(keys)


def test_hub_without_rows_is_cached_as_empty(store):
    master = make_master(hubs=(1,), days=30)
    db = FakeDB(master)
    t = inc_template()
    r1 = load(t, [1, 99], D(1, 1), D(1, 10), store, db)           # хаба 99 в БД нет
    db.calls.clear()
    r2 = load(t, [1, 99], D(1, 1), D(1, 10), store, db)
    assert db.calls == [] and len(r1.df) == len(r2.df) == 10      # «пусто» тоже закэшировано


def test_all_empty_result_keeps_columns(store):
    db = FakeDB(make_master(hubs=(1,), days=5))
    r = load(inc_template(), [42], D(1, 1), D(1, 3), store, db)
    assert r.df.empty and list(r.df.columns) == ["hub_id", "metric_date", "orders", "revenue"]


def test_fresh_days_are_refetched_every_time(store, db):
    t = inc_template()
    a, b = D(2, 20), D(2, 29)                                     # 29 февраля свежий
    r1 = load(t, [1], a, b, store, db)
    assert r1.db_queries_count == 1 and len(r1.df) == 10
    db.calls.clear()
    r2 = load(t, [1], a, b, store, db)
    assert db.calls == [((1,), D(2, 29), D(2, 29))]               # только свежий день
    assert r2.from_cache_rows == 9 and r2.from_db_rows == 1
    same_frame(r2.df, db.expected([1], a, b))


def test_changed_template_reloads(store, db):
    load(inc_template(), [1], D(1, 1), D(1, 5), store, db)
    db.calls.clear()
    load(inc_template(sql=inc_template().sql + " ORDER BY 1"), [1], D(1, 1), D(1, 5), store, db)
    assert len(db.calls) == 1


def test_validation_errors_do_not_touch_db_or_cache(store, db):
    t = inc_template()
    for args in ([[], D(1, 1), D(1, 2)], [[1], D(1, 5), D(1, 1)], [[1], D(1, 1), date(2030, 1, 1)]):
        with pytest.raises(ValueError):
            load(t, *args, store, db)
    assert db.calls == [] and store.list_entries() == []


def test_template_without_key_columns_is_rejected(store):
    bad = lambda sql, params: pd.DataFrame({"x": [1]})
    with pytest.raises(LoaderError, match="hub_id"):
        load_template(inc_template(), [1], D(1, 1), D(1, 2), store, fetcher=bad)


def test_needs_pool_or_fetcher(store):
    with pytest.raises(ValueError):
        load_template(inc_template(), [1], D(1, 1), D(1, 2), store)


def test_single_flight_two_threads_same_request(store):
    db = FakeDB(make_master(hubs=(1, 2), days=40), delay=0.2)
    t = inc_template()
    results = []

    def work():
        results.append(load(t, [1, 2], D(1, 1), D(1, 20), store, db))

    threads = [threading.Thread(target=work) for _ in range(2)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert len(db.calls) == 1                                     # второй дождался и взял из кэша
    assert sorted(r.db_queries_count for r in results) == [0, 1]
    same_frame(results[0].df, results[1].df)


# ---- full ---------------------------------------------------------------
def test_full_mode_caches_exact_request_only(store, db):
    t = full_template()
    r1 = load(t, [1, 2], D(1, 1), D(1, 10), store, db)
    assert r1.db_queries_count == 1
    db.calls.clear()
    r2 = load(t, [2, 1], D(1, 1), D(1, 10), store, db)
    assert db.calls == [] and r2.from_cache_only
    load(t, [1, 2], D(1, 1), D(1, 11), store, db)                 # соседний период = новый запрос целиком
    assert db.calls == [((1, 2), D(1, 1), D(1, 11))]


def test_full_mode_with_fresh_days_is_not_cached(store, db):
    t = full_template()
    load(t, [1], D(2, 20), D(2, 29), store, db)
    load(t, [1], D(2, 20), D(2, 29), store, db)
    assert len(db.calls) == 2


def test_full_mode_single_flight(store):
    db = FakeDB(make_master(hubs=(1,), days=40), delay=0.2)
    t = full_template()
    threads = [threading.Thread(target=lambda: load(t, [1], D(1, 1), D(1, 20), store, db)) for _ in range(3)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert len(db.calls) == 1


# ---- fetch_from_db (поддельный пул) ------------------------------------------
Col = namedtuple("Col", "name")


class FakeCursor:
    def __init__(self, log):
        self.log, self.description = log, [Col("hub_id"), Col("n")]

    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None): self.log.append((sql, params))
    def fetchall(self): return [(1, 10), (2, 20)]
    def fetchmany(self, n): return [(1, 10), (2, 20)][:n]


class FakeConn:
    def __init__(self, log): self.log = log
    def cursor(self): return FakeCursor(self.log)


class FakePool:
    def __init__(self): self.log, self.used = [], 0

    def connection(self):
        pool = self

        class Ctx:
            def __enter__(self_inner):
                pool.used += 1
                return FakeConn(pool.log)
            def __exit__(self_inner, *a): return False

        return Ctx()


def test_fetch_from_db_runs_read_only_then_clean_sql():
    pool = FakePool()
    df = fetch_from_db("SELECT hub_id, 1 AS n FROM hubs /* c */ WHERE hub_id = ANY(%(hub_ids)s);", {"hub_ids": [1]}, pool)
    assert pool.log[0][0] == "SET TRANSACTION READ ONLY"          # сначала READ ONLY
    sql, params = pool.log[1]
    assert "/*" not in sql and not sql.endswith(";")              # выполняется clean_sql
    assert params == {"hub_ids": [1]}
    assert list(df.columns) == ["hub_id", "n"] and len(df) == 2


def test_fetch_from_db_row_limit():
    pool = FakePool()
    with pytest.raises(LoaderError, match="лимит"):
        fetch_from_db("SELECT hub_id, 1 AS n FROM hubs", {}, pool, max_rows=1)
    df = fetch_from_db("SELECT hub_id, 1 AS n FROM hubs", {}, pool, max_rows=2)
    assert len(df) == 2


@pytest.mark.parametrize("sql", ["DROP TABLE hubs", "SELECT 1; DELETE FROM hubs", "SELECT pg_sleep(5)"])
def test_unsafe_sql_never_reaches_the_pool(sql):
    pool = FakePool()
    with pytest.raises(UnsafeQueryError):
        fetch_from_db(sql, {}, pool)
    assert pool.used == 0 and pool.log == []
