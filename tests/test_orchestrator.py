import threading
import time
from datetime import date

import pytest

from app.cache.store import CacheStore
from app.loader.orchestrator import run_package
from app.sql.template_loader import QueryPackage
from tests.helpers import FakeDB, full_template, inc_template, make_master, same_frame

TODAY = date(2024, 3, 1)
D = lambda m, d: date(2024, m, d)


@pytest.fixture
def store(tmp_path):
    return CacheStore(tmp_path / "cache", fresh_days=2, today_fn=lambda: TODAY)


@pytest.fixture
def templates():
    ts = [inc_template("a"), inc_template("b"), full_template("c")]
    return {t.name: t for t in ts}


@pytest.fixture
def db():
    return FakeDB(make_master(hubs=(1, 2), days=40))


def pkg(*names):
    return QueryPackage(name="p", description="", templates=tuple(names))


def test_all_templates_run_and_results_keep_package_order(store, templates, db):
    res = run_package(pkg("c", "a", "b"), templates, [1, 2], D(1, 1), D(1, 10), cache=store, fetcher=db)
    assert res.ok and list(res.results) == ["c", "a", "b"]
    for df in res.results.values():
        same_frame(df, db.expected([1, 2], D(1, 1), D(1, 10)))
    assert res.total_db_queries == 3 and res.total_from_db_rows == 60 and res.total_from_cache_rows == 0


def test_second_run_is_all_from_cache(store, templates, db):
    run_package(pkg("a", "b", "c"), templates, [1, 2], D(1, 1), D(1, 10), cache=store, fetcher=db)
    db.calls.clear()
    res = run_package(pkg("a", "b", "c"), templates, [1, 2], D(1, 1), D(1, 10), cache=store, fetcher=db)
    assert db.calls == [] and res.total_db_queries == 0 and res.total_from_cache_rows == 60


def test_one_failure_does_not_break_others(store, templates, db):
    def flaky(sql, params):
        if "boom" in sql:
            raise RuntimeError("БД упала")
        return db(sql, params)

    templates["b"] = inc_template("b", sql=templates["b"].sql + " AND 'boom' <> ''")
    res = run_package(pkg("a", "b", "c"), templates, [1], D(1, 1), D(1, 5), cache=store, fetcher=flaky)
    assert not res.ok
    assert set(res.results) == {"a", "c"}
    assert "RuntimeError" in res.errors["b"] and "БД упала" in res.errors["b"]


def test_validation_error_is_reported_per_template(store, templates, db):
    res = run_package(pkg("a", "c"), templates, [], D(1, 1), D(1, 5), cache=store, fetcher=db)
    assert set(res.errors) == {"a", "c"} and res.results == {}


def test_progress_callback_called_from_calling_thread(store, templates, db):
    calls, main = [], threading.get_ident()

    def cb(name, done, total):
        calls.append((name, done, total, threading.get_ident()))

    run_package(pkg("a", "b", "c"), templates, [1], D(1, 1), D(1, 5), cache=store, fetcher=db, progress_cb=cb)
    assert [c[1] for c in calls] == [1, 2, 3] and {c[2] for c in calls} == {3}
    assert {c[0] for c in calls} == {"a", "b", "c"}
    assert {c[3] for c in calls} == {main}


def test_progress_reports_failures_too(store, templates):
    seen = []
    run_package(pkg("a", "b"), templates, [1], D(1, 1), D(1, 5), cache=store,
                fetcher=lambda s, p: (_ for _ in ()).throw(RuntimeError("x")),
                progress_cb=lambda n, d, t: seen.append(d))
    assert seen == [1, 2]


def test_runs_in_parallel_and_respects_max_workers(store, templates):
    active, peak, lock = 0, 0, threading.Lock()
    master = make_master(hubs=(1,), days=10)

    def slow(sql, params):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return master

    t0 = time.perf_counter()
    run_package(pkg("a", "b", "c"), templates, [1], D(1, 1), D(1, 5), cache=store, fetcher=slow, max_workers=3)
    assert peak >= 2 and time.perf_counter() - t0 < 0.4           # параллельно, а не 3 x 0.15

    store.clear()
    active = peak = 0
    run_package(pkg("a", "b", "c"), templates, [1], D(1, 1), D(1, 5), cache=store, fetcher=slow, max_workers=1)
    assert peak == 1
