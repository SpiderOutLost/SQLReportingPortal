"""Загрузка одного шаблона: кэш + догрузка недостающего из БД."""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Iterable, Optional

import pandas as pd

from app.cache.intervals import Interval, intersect_all, subtract
from app.cache.store import CacheError, CacheStore
from app.sql.formatter import build_params, format_template
from app.sql.safety import assert_safe
from app.sql.template_loader import QueryTemplate

Fetcher = Callable[[str, dict], pd.DataFrame]


class LoaderError(RuntimeError):
    pass


@dataclass(frozen=True)
class LoadResult:
    df: pd.DataFrame
    from_cache_rows: int
    from_db_rows: int
    db_queries_count: int
    elapsed_s: float = 0.0

    @property
    def from_cache_only(self) -> bool:
        return self.db_queries_count == 0


def fetch_from_db(
    sql: str,
    params: dict[str, Any],
    pool,
    *,
    max_rows: Optional[int] = None,
) -> pd.DataFrame:
    """Единственное место, где приложение отправляет запрос в БД.

    1. assert_safe: проверка и очистка запроса (выполняется именно clean_sql);
    2. READ ONLY транзакция: дополнительный слой. Он НЕ заменяет проверку
       в коде, а страхует на случай, если парсер и Postgres разойдутся во мнениях.
    Таймаут запроса задаёт пул (statement_timeout у соединения).
    max_rows ограничивает объём результата, чтобы не выгрузить в память лишнее.
    """
    clean_sql = assert_safe(sql)
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")  # первая команда транзакции
            cur.execute(clean_sql, params)
            columns = [d.name for d in cur.description]
            if max_rows is None:
                rows = cur.fetchall()
            else:
                rows = cur.fetchmany(max_rows + 1)
                if len(rows) > max_rows:
                    raise LoaderError(
                        f"Результат превышает лимит {max_rows} строк — "
                        "сузьте период или набор хабов (MAX_ROWS)"
                    )
    return pd.DataFrame(rows, columns=columns)


def _require_columns(template: QueryTemplate, df: pd.DataFrame) -> None:
    missing = [c for c in (template.hub_column, template.date_column) if c not in df.columns]
    if missing:
        raise LoaderError(
            f"Шаблон {template.name} (incremental) не вернул колонки {missing}: "
            f"по ним строки привязываются к хабу и дате. Колонки результата: {list(df.columns)}"
        )


def _in_date_interval(series: pd.Series, interval: Interval) -> pd.Series:
    ts = pd.to_datetime(series)
    return (ts >= pd.Timestamp(interval.start)) & (ts <= pd.Timestamp(interval.end))


def _assemble(frames: list[pd.DataFrame], columns: Optional[list[str]]) -> pd.DataFrame:
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame(columns=columns or [])
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0].reset_index(drop=True)


def _load_incremental(
    template: QueryTemplate,
    hubs: list[int],
    requested: Interval,
    cache: CacheStore,
    fetch: Fetcher,
    max_days: int,
) -> tuple[pd.DataFrame, int, int, int]:
    hub_col, date_col = template.hub_column, template.date_column
    keys = [cache.entry_key(template, h) for h in hubs]
    cached_frames: list[pd.DataFrame] = []
    fetched_frames: list[pd.DataFrame] = []
    queries = 0
    columns: Optional[list[str]] = None

    def fetch_gaps(gaps_by_hub: dict[int, list[Interval]]) -> None:
        """Догружает переданные дыры: группирует хабы по каждому интервалу."""
        nonlocal queries, columns
        groups: dict[Interval, list[int]] = defaultdict(list)
        for hub, gaps in gaps_by_hub.items():
            for gap in gaps:
                groups[gap].append(hub)

        for gap, group in groups.items():
            sql, params = format_template(
                template, build_params(group, gap.start, gap.end, max_days=max_days)
            )
            df = fetch(sql, params)
            queries += 1
            _require_columns(template, df)
            columns = list(df.columns)
            # Шаблон может вернуть лишние строки (другой период, лишние хабы):
            # в результат и в кэш попадает только запрошенный срез.
            mask = df[hub_col].isin(group) & _in_date_interval(df[date_col], gap)
            df = df[mask].reset_index(drop=True)
            for hub in group:
                cache.append(template, hub, df[df[hub_col] == hub], gap)
            fetched_frames.append(df)

    # Блокировка на всё время «посмотреть покрытие -> догрузить -> записать»:
    # второй пользователь с тем же запросом дождётся и возьмёт готовое из кэша.
    with cache.locked(*keys):
        gaps_by_hub: dict[int, list[Interval]] = {}
        covered_by_hub: dict[int, list[Interval]] = {}
        for hub in hubs:
            coverage = cache.coverage(template, hub)
            gaps_by_hub[hub] = subtract(requested, coverage)
            covered_by_hub[hub] = intersect_all(requested, coverage)

        fetch_gaps(gaps_by_hub)

        broken: dict[int, list[Interval]] = defaultdict(list)
        for hub in hubs:
            for part in covered_by_hub[hub]:
                try:
                    cached = cache.read(template, hub, part)
                except CacheError:
                    # битый parquet уже удалён из кэша — перезагрузим этот кусок из БД
                    broken[hub].append(part)
                    continue
                if columns is None and len(cached.columns):
                    columns = list(cached.columns)
                cached_frames.append(cached)
        if broken:
            fetch_gaps(dict(broken))

    cached_df = _assemble(cached_frames, columns)
    fetched_df = _assemble(fetched_frames, columns)
    result = _assemble([cached_df, fetched_df], columns)
    if len(result):
        order = pd.to_datetime(result[date_col]).to_frame("d")
        order["h"] = result[hub_col].to_numpy()
        # стабильная сортировка: порядок строк внутри (хаб, день) остаётся как в запросе
        result = result.iloc[order.sort_values(["h", "d"], kind="stable").index].reset_index(drop=True)
    return result, len(cached_df), len(fetched_df), queries


def _load_full(
    template: QueryTemplate,
    hubs: list[int],
    requested: Interval,
    cache: CacheStore,
    fetch: Fetcher,
    max_days: int,
) -> tuple[pd.DataFrame, int, int, int]:
    cached = cache.get_full(template, hubs, requested)
    if cached is not None:
        return cached, len(cached), 0, 0
    with cache.locked(cache.full_entry_key(template, hubs, requested)):
        cached = cache.get_full(template, hubs, requested)  # вдруг успел другой поток
        if cached is not None:
            return cached, len(cached), 0, 0
        sql, params = format_template(
            template, build_params(hubs, requested.start, requested.end, max_days=max_days)
        )
        df = fetch(sql, params)
        cache.put_full(template, hubs, requested, df)
        return df, 0, len(df), 1


def load_template(
    template: QueryTemplate,
    hub_ids: Iterable[int],
    date_from: date,
    date_to: date,
    cache: CacheStore,
    pool=None,
    *,
    max_days: int = 366,
    max_rows: Optional[int] = None,
    fetcher: Optional[Fetcher] = None,
) -> LoadResult:
    """Возвращает данные шаблона за период, добирая из БД только недостающее.

    fetcher можно подменить (тесты, нагрузочные прогоны); по умолчанию
    запрос идёт через fetch_from_db и пул.
    """
    started = time.perf_counter()
    params = build_params(hub_ids, date_from, date_to, max_days=max_days)  # проверка ввода
    hubs = params["hub_ids"]
    requested = Interval(date_from, date_to)

    if fetcher is None:
        if pool is None:
            raise ValueError("Нужен pool или fetcher")
        fetch: Fetcher = lambda sql, p: fetch_from_db(sql, p, pool, max_rows=max_rows)
    else:
        fetch = fetcher

    if template.cache_mode == "incremental":
        df, from_cache, from_db, queries = _load_incremental(template, hubs, requested, cache, fetch, max_days)
    else:
        df, from_cache, from_db, queries = _load_full(template, hubs, requested, cache, fetch, max_days)

    return LoadResult(df, from_cache, from_db, queries, time.perf_counter() - started)
