"""Запуск пакета запросов: параллельно, с изоляцией ошибок и прогрессом."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable, Optional

import pandas as pd

from app.cache.store import CacheStore
from app.loader.incremental import Fetcher, LoadResult, load_template
from app.sql.template_loader import QueryPackage, QueryTemplate

ProgressCallback = Callable[[str, int, int], None]


@dataclass
class PackageResult:
    loads: dict[str, LoadResult] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    elapsed_s: float = 0.0

    @property
    def results(self) -> dict[str, pd.DataFrame]:
        return {name: load.df for name, load in self.loads.items()}

    @property
    def total_db_queries(self) -> int:
        return sum(load.db_queries_count for load in self.loads.values())

    @property
    def total_from_cache_rows(self) -> int:
        return sum(load.from_cache_rows for load in self.loads.values())

    @property
    def total_from_db_rows(self) -> int:
        return sum(load.from_db_rows for load in self.loads.values())

    @property
    def ok(self) -> bool:
        return not self.errors


def run_package(
    package: QueryPackage,
    templates: dict[str, QueryTemplate],
    hub_ids: Iterable[int],
    date_from: date,
    date_to: date,
    *,
    cache: CacheStore,
    pool=None,
    max_workers: int = 4,
    max_days: int = 366,
    max_rows: Optional[int] = None,
    progress_cb: Optional[ProgressCallback] = None,
    fetcher: Optional[Fetcher] = None,
) -> PackageResult:
    """Выполняет все шаблоны пакета параллельно.

    max_workers передавайте не больше pool_max: лишние потоки всё равно будут
    ждать соединение в пуле. Ошибка одного запроса не роняет остальные: она
    попадает в PackageResult.errors. progress_cb вызывается из вызывающего
    потока (не из рабочих), поэтому в нём безопасно трогать элементы Streamlit.
    """
    hub_list = list(hub_ids)
    names = list(package.templates)
    total = len(names)
    started = time.perf_counter()
    outcome = PackageResult()
    loaded: dict[str, LoadResult] = {}

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, total))) as executor:
        futures = {
            executor.submit(
                load_template, templates[name], hub_list, date_from, date_to,
                cache, pool, max_days=max_days, max_rows=max_rows, fetcher=fetcher,
            ): name
            for name in names
        }
        for done, future in enumerate(as_completed(futures), start=1):
            name = futures[future]
            try:
                loaded[name] = future.result()
            except Exception as exc:  # изоляция: один сбойный запрос не роняет пакет
                outcome.errors[name] = f"{type(exc).__name__}: {exc}"
            if progress_cb is not None:
                progress_cb(name, done, total)

    outcome.loads = {name: loaded[name] for name in names if name in loaded}  # порядок пакета
    outcome.elapsed_s = time.perf_counter() - started
    return outcome
