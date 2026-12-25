"""Общие помощники для тестов кэша и загрузчика (БД не нужна)."""
import threading
import time
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd

from app.sql.template_loader import QueryTemplate

SQL = (
    "SELECT hub_id, metric_date, orders, revenue FROM metrics_daily "
    "WHERE hub_id = ANY({{hub_ids}}) AND metric_date BETWEEN {{date_from}} AND {{date_to}}"
)


def inc_template(name="t_inc", sql=SQL) -> QueryTemplate:
    return QueryTemplate(
        name=name, description="", cache_mode="incremental", sql=sql,
        date_column="metric_date", hub_column="hub_id",
    )


def full_template(name="t_full", sql=SQL) -> QueryTemplate:
    return QueryTemplate(name=name, description="", cache_mode="full", sql=sql)


def make_master(hubs=(1, 2, 3), start=date(2024, 1, 1), days=60) -> pd.DataFrame:
    """«Таблица в БД»: Decimal и date, как у настоящего psycopg2."""
    rows = []
    for h in hubs:
        for i in range(days):
            rows.append((h, start + timedelta(days=i), h * 100 + i, Decimal(f"{h * 10 + i}.50")))
    return pd.DataFrame(rows, columns=["hub_id", "metric_date", "orders", "revenue"])


class FakeDB:
    """Подменяет БД: режет master по параметрам запроса и считает обращения."""

    def __init__(self, master: pd.DataFrame, delay: float = 0.0):
        self.master = master
        self.delay = delay
        self.calls: list[tuple[tuple[int, ...], date, date]] = []
        self._lock = threading.Lock()

    def __call__(self, sql: str, params: dict) -> pd.DataFrame:
        with self._lock:
            self.calls.append((tuple(params["hub_ids"]), params["date_from"], params["date_to"]))
        if self.delay:
            time.sleep(self.delay)
        m = self.master
        mask = (
            m["hub_id"].isin(params["hub_ids"])
            & (m["metric_date"] >= params["date_from"])
            & (m["metric_date"] <= params["date_to"])
        )
        return m[mask].reset_index(drop=True)

    def expected(self, hubs, a: date, b: date) -> pd.DataFrame:
        m = self.master
        mask = m["hub_id"].isin(hubs) & (m["metric_date"] >= a) & (m["metric_date"] <= b)
        return m[mask].sort_values(["hub_id", "metric_date"]).reset_index(drop=True)


def same_frame(actual: pd.DataFrame, expected: pd.DataFrame) -> None:
    key = ["hub_id", "metric_date"]
    a = actual.sort_values(key).reset_index(drop=True)
    e = expected.sort_values(key).reset_index(drop=True)
    pd.testing.assert_frame_equal(a[list(e.columns)], e, check_dtype=False)
