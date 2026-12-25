"""Интеграционные тесты: нужна запущенная БД с данными (docker compose up -d; python -m app.db.seed).

Запуск:  pytest -m integration
Без доступной БД тесты пропускаются.
"""
from datetime import timedelta

import pandas as pd
import psycopg2
import pytest

from app.cache.intervals import Interval
from app.cache.store import CacheStore
from app.config import load_settings
from app.db.pool import ConnectionPool
from app.loader.incremental import fetch_from_db, load_template
from app.loader.orchestrator import run_package
from app.sql.formatter import build_params, format_template
from app.sql.template_loader import DEFAULT_TEMPLATES_DIR, QueryPackage, load_templates

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings():
    try:
        return load_settings()
    except ValueError as exc:
        pytest.skip(f"нет настроек БД: {exc}")


@pytest.fixture(scope="module")
def pool(settings):
    try:
        p = ConnectionPool(settings)
    except psycopg2.OperationalError as exc:
        pytest.skip(f"БД недоступна: {exc}")
    yield p
    p.close_all()


@pytest.fixture(scope="module")
def env(pool):
    """Хабы и период из самой БД: тест не зависит от того, когда запускали seed."""
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT min(metric_date), max(metric_date) FROM metrics_daily")
        first, last = cur.fetchone()
        cur.execute("SELECT hub_id FROM hubs ORDER BY hub_id LIMIT 5")
        hubs = [r[0] for r in cur.fetchall()]
    if first is None or (last - first).days < 60:
        pytest.skip("нужно минимум 60 дней данных: python -m app.db.seed --days 365 --reset")
    return {"hubs": hubs, "a": first, "b": first + timedelta(days=29), "c": first + timedelta(days=59)}


@pytest.fixture(scope="module")
def templates():
    return load_templates(DEFAULT_TEMPLATES_DIR)


@pytest.fixture
def store(tmp_path):
    return CacheStore(tmp_path / "cache", fresh_days=2)  # период теста далеко в прошлом


def direct(template, pool, hubs, a, b) -> pd.DataFrame:
    sql, params = format_template(template, build_params(hubs, a, b))
    return fetch_from_db(sql, params, pool)


def assert_same(actual: pd.DataFrame, expected: pd.DataFrame) -> None:
    cols = list(expected.columns)
    a = actual[cols].sort_values(cols, kind="stable").reset_index(drop=True)
    e = expected.sort_values(cols, kind="stable").reset_index(drop=True)
    pd.testing.assert_frame_equal(a, e, check_dtype=False)


def test_all_templates_cached_result_equals_direct_db_result(pool, store, templates, env):
    package = QueryPackage("all", "", tuple(templates))
    kwargs = dict(cache=store, pool=pool, max_workers=8)  # 8 потоков на пул из 5: лишние ждут, а не падают
    first = run_package(package, templates, env["hubs"], env["a"], env["c"], **kwargs)
    assert first.ok, first.errors
    assert first.total_db_queries >= len(templates) and first.total_from_cache_rows == 0

    second = run_package(package, templates, env["hubs"], env["a"], env["c"], **kwargs)
    assert second.ok and second.total_db_queries == 0                    # ни одного обращения к БД
    assert second.total_from_db_rows == 0

    for name, t in templates.items():
        expected = direct(t, pool, env["hubs"], env["a"], env["c"])
        assert_same(first.results[name], expected)
        assert_same(second.results[name], expected)


def test_incremental_extension_loads_only_new_days_and_stays_correct(pool, store, templates, env):
    t = templates["hub_daily_summary"]
    load_template(t, env["hubs"], env["a"], env["b"], store, pool)
    r = load_template(t, env["hubs"], env["a"], env["c"], store, pool)
    assert r.db_queries_count == 1                                       # только b+1 .. c
    assert r.from_cache_rows > 0 and r.from_db_rows > 0
    assert_same(r.df, direct(t, pool, env["hubs"], env["a"], env["c"]))
    assert store.coverage(t, env["hubs"][0]) == [Interval(env["a"], env["c"])]


def test_window_templates_are_correct_only_because_they_are_full(pool, store, templates, env):
    """Накопительная сумма за [a..c] отличается от «склейки» [a..b] и [b+1..c]: поэтому full."""
    t = templates["running_orders"]
    whole = load_template(t, env["hubs"], env["a"], env["c"], store, pool).df
    left = direct(t, pool, env["hubs"], env["a"], env["b"])
    right = direct(t, pool, env["hubs"], env["b"] + timedelta(days=1), env["c"])
    stitched = pd.concat([left, right], ignore_index=True)
    cols = ["hub_id", "metric_date", "orders_cumulative"]
    merged = whole[cols].merge(stitched[cols], on=["hub_id", "metric_date"], suffixes=("_whole", "_stitched"))
    assert (merged["orders_cumulative_whole"] != merged["orders_cumulative_stitched"]).any()


def test_read_only_transaction_blocks_writes_at_db_level(pool):
    """Дополнительный слой защиты: даже если бы запись проскочила проверку в коде."""
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        with pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("UPDATE hubs SET region = region")


def test_pool_is_healthy_after_everything(pool):
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1")
        assert cur.fetchone() == (1,)
