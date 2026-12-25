"""Файловый кэш результатов запросов.

Раскладка:
    <cache_dir>/<шаблон>/hub_<id>.parquet   строки incremental-шаблона по одному хабу
    <cache_dir>/<шаблон>/hub_<id>.json      метаданные: покрытые интервалы, колонки, хэш SQL
    <cache_dir>/<шаблон>/full_<ключ>.parquet результат full-шаблона целиком (ключ = хэш запроса)

Принципы:
  * Покрытие хранится отдельно от данных: "хаб без строк за период" отличается
    от "период не загружали".
  * Запись атомарна: временный файл рядом, затем os.replace. Параллельный читатель
    видит либо старый файл, либо новый, но не половину.
  * Данные пишутся раньше метаданных. Сбой между ними оставляет лишние строки без
    покрытия (безвредно: при догрузке они заменяются), но не покрытие без данных.
  * Свежие дни (последние fresh_days) не попадают в кэш: данные за них ещё неполные.
  * Любое изменение SQL шаблона меняет его отпечаток и обесценивает старый кэш.
  * Блокировки потокобезопасны внутри процесса. Между процессами защищает только
    атомарность записи: худший случай - потерянное обновление покрытия (лишняя
    догрузка), но не испорченный файл.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator, Optional, Sequence

import pandas as pd

from app.cache.intervals import Interval, clip_end, merge_intervals
from app.sql.template_loader import QueryTemplate

META_VERSION = 1
_LOCK_STRIPES = 64


class CacheError(RuntimeError):
    pass


def template_fingerprint(template: QueryTemplate) -> str:
    """Отпечаток шаблона: при его изменении старый кэш считается недействительным."""
    raw = "|".join(
        [template.cache_mode, str(template.date_column), str(template.hub_column), template.sql]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------- файловые утилиты
#функция реализует атомарную запись файла на диск через временный файл
def _atomic_write(path: Path, writer: Callable[[str], None]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    try:
        writer(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _write_parquet(path: Path, df: pd.DataFrame) -> None:
    _atomic_write(path, lambda tmp: df.to_parquet(tmp, engine="pyarrow", index=False))


def _write_json(path: Path, data: dict) -> None:
    def writer(tmp: str) -> None:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)

    _atomic_write(path, writer)


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _in_interval(df: pd.DataFrame, date_col: str, iv: Interval) -> pd.Series:
    ts = pd.to_datetime(df[date_col])
    return (ts >= pd.Timestamp(iv.start)) & (ts <= pd.Timestamp(iv.end))


def _sorted_by_date(df: pd.DataFrame, date_col: str) -> pd.DataFrame:
    # стабильная сортировка: порядок строк внутри одного дня сохраняется
    order = pd.to_datetime(df[date_col]).argsort(kind="stable")
    return df.iloc[order].reset_index(drop=True)


def _concat(frames: Sequence[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if len(f)]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0].reset_index(drop=True)

#потокобезопасное файловое хранилище
class CacheStore:
    def __init__(
        self,
        cache_dir: Path | str,
        *,
        fresh_days: int = 1,
        today_fn: Callable[[], date] = date.today,
    ) -> None:
        if fresh_days < 0:
            raise ValueError("fresh_days не может быть отрицательным")
        self._root = Path(cache_dir)
        self._fresh_days = fresh_days
        self._today_fn = today_fn
        # Полосы блокировок: фиксированный размер, не растёт от числа ключей
        # (в full-режиме ключ включает период и SQL, ключей может быть много).
        self._lock_stripes = tuple(threading.RLock() for _ in range(_LOCK_STRIPES))
        # Защищает файловые операции и удаление дерева кэша от гонок
        # (clear/invalidate против read/append). RLock, т.к. вызовы вложенные.
        self._tree_lock = threading.RLock()

    # ------------------------------------------------------------ свежесть
    @property
    def horizon(self) -> date:
        """Последний день, который разрешено считать окончательным."""
        return self._today_fn() - timedelta(days=self._fresh_days)

    # ----------------------------------------------------------- блокировки
    @staticmethod
    def entry_key(template: QueryTemplate, hub_id: int) -> str:
        return f"{template.name}:{hub_id}"

    def full_entry_key(self, template: QueryTemplate, hub_ids: Iterable[int], iv: Interval) -> str:
        return f"{template.name}:full:{self.full_key(template, hub_ids, iv)}"

    @contextmanager
    def locked(self, *keys: str) -> Iterator[None]:
        """Берёт блокировки всех ключей в фиксированном порядке (без взаимных блокировок).

        Блокировка реентерабельна: append внутри locked того же ключа не зависает.
        Держать её на время запроса к БД нужно, чтобы второй пользователь с тем же
        запросом дождался первого и взял результат из кэша, а не грузил заново.
        """
        indices = sorted({hash(k) % _LOCK_STRIPES for k in keys})
        with ExitStack() as stack:
            for index in indices:
                lock = self._lock_stripes[index]
                lock.acquire()
                stack.callback(lock.release)
            yield

    # -------------------------------------------------------------- пути
    def _dir(self, template: QueryTemplate) -> Path:
        return self._root / template.name

    def _data_path(self, template: QueryTemplate, hub_id: int) -> Path:
        return self._dir(template) / f"hub_{int(hub_id)}.parquet"

    def _meta_path(self, template: QueryTemplate, hub_id: int) -> Path:
        return self._dir(template) / f"hub_{int(hub_id)}.json"

    # ------------------------------------------------------- incremental
    def _load_meta(self, template: QueryTemplate, hub_id: int) -> Optional[dict]:
        path = self._meta_path(template, hub_id)
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None  # битый файл = нет кэша
        if meta.get("version") != META_VERSION or meta.get("sql_hash") != template_fingerprint(template):
            return None  # другая версия формата или шаблон изменился
        return meta

    def coverage(self, template: QueryTemplate, hub_id: int) -> list[Interval]:
        meta = self._load_meta(template, hub_id)
        if meta is None:
            return []
        try:
            return merge_intervals(
                Interval(date.fromisoformat(a), date.fromisoformat(b)) for a, b in meta["covered"]
            )
        except (KeyError, ValueError, TypeError):
            return []

    def read(self, template: QueryTemplate, hub_id: int, interval: Interval) -> pd.DataFrame:
        """Строки хаба за interval. Вызывать для покрытых частей (см. coverage).

        При повреждённом parquet запись кэша удаляется и бросается CacheError:
        загрузчик трактует это как промах и перезагружает этот интервал из БД.
        """
        with self._tree_lock:
            meta = self._load_meta(template, hub_id)
            if meta is None:
                return pd.DataFrame()
            path = self._data_path(template, hub_id)
            if not path.exists():
                return pd.DataFrame(columns=meta.get("columns", []))
            try:
                df = pd.read_parquet(path, engine="pyarrow")
            except Exception as exc:
                # битый файл: убираем и данные, и покрытие, чтобы не отдавать пустоту как кэш
                _unlink(self._meta_path(template, hub_id))
                _unlink(path)
                raise CacheError(f"Повреждён файл кэша {path}: {exc}") from exc
            return df[_in_interval(df, template.date_column, interval)].reset_index(drop=True)

    def append(
        self, template: QueryTemplate, hub_id: int, df: pd.DataFrame, interval: Interval
    ) -> Optional[Interval]:
        """Сохраняет строки df за interval и помечает interval покрытым.

        Строки за interval ЗАМЕНЯЮТ прежние (повторная загрузка не плодит дубли).
        Свежие дни не сохраняются и не помечаются покрытыми. Возвращает реально
        покрытую часть или None, если весь interval свежий.
        """
        date_col = template.date_column
        if not date_col or date_col not in df.columns:
            raise CacheError(f"В результате шаблона {template.name} нет колонки даты {date_col!r}")
        cover = clip_end(interval, self.horizon)
        if cover is None:
            return None

        with self.locked(self.entry_key(template, hub_id)):
            with self._tree_lock:
                meta = self._load_meta(template, hub_id)
                data_path = self._data_path(template, hub_id)

                existing = pd.DataFrame()
                old_cover: list[Interval] = []
                if meta is not None:
                    old_cover = self.coverage(template, hub_id)
                    if data_path.exists():
                        try:
                            existing = pd.read_parquet(data_path, engine="pyarrow")
                            existing = existing[~_in_interval(existing, date_col, cover)]
                        except Exception:
                            # старый parquet нечитаем: его данные и покрытие недействительны
                            existing = pd.DataFrame()
                            old_cover = []

                fresh_rows = df[_in_interval(df, date_col, cover)] if len(df) else df
                merged = _concat([existing, fresh_rows])

                if len(merged):
                    _write_parquet(data_path, _sorted_by_date(merged, date_col))
                else:
                    _unlink(data_path)  # включая файл от прежней версии шаблона

                _write_json(
                    self._meta_path(template, hub_id),
                    {
                        "version": META_VERSION,
                        "sql_hash": template_fingerprint(template),
                        "columns": [str(c) for c in df.columns],
                        "covered": [[iv.start.isoformat(), iv.end.isoformat()] for iv in merge_intervals(old_cover + [cover])],
                        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    },
                )
                return cover

    # -------------------------------------------------------------- full
    def full_key(self, template: QueryTemplate, hub_ids: Iterable[int], iv: Interval) -> str:
        raw = f"{template_fingerprint(template)}|{sorted(set(hub_ids))}|{iv.start}|{iv.end}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def _full_path(self, template: QueryTemplate, hub_ids: Iterable[int], iv: Interval) -> Path:
        return self._dir(template) / f"full_{self.full_key(template, hub_ids, iv)}.parquet"

    def get_full(self, template: QueryTemplate, hub_ids: Iterable[int], iv: Interval) -> Optional[pd.DataFrame]:
        with self._tree_lock:
            path = self._full_path(template, hub_ids, iv)
            if not path.exists():
                return None
            try:
                return pd.read_parquet(path, engine="pyarrow")
            except Exception:  # битый файл = промах кэша
                _unlink(path)
                return None

    def put_full(self, template: QueryTemplate, hub_ids: Iterable[int], iv: Interval, df: pd.DataFrame) -> bool:
        """Период со свежими днями не кэшируется (он будет меняться). True, если сохранено."""
        with self._tree_lock:
            if iv.end > self.horizon:
                return False
            _write_parquet(self._full_path(template, hub_ids, iv), df.reset_index(drop=True))
            return True

    # ------------------------------------------------------------ сервис
    def list_entries(self) -> list[dict]:
        """Что лежит в кэше (для страницы «Кэш» в интерфейсе)."""
        entries: list[dict] = []
        with self._tree_lock:
            if not self._root.exists():
                return entries
            for tdir in sorted(p for p in self._root.iterdir() if p.is_dir()):
                for meta_path in sorted(tdir.glob("hub_*.json")):
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        covered = [f"{a}..{b}" for a, b in meta["covered"]]
                    except (OSError, ValueError, KeyError):
                        continue
                    data = meta_path.with_suffix(".parquet")
                    entries.append({
                        "template": tdir.name,
                        "kind": "incremental",
                        "hub_id": int(meta_path.stem.removeprefix("hub_")),
                        "covered": covered,
                        "size_bytes": data.stat().st_size if data.exists() else 0,
                        "updated_at": meta.get("updated_at"),
                    })
                for full in sorted(tdir.glob("full_*.parquet")):
                    entries.append({
                        "template": tdir.name, "kind": "full", "hub_id": None,
                        "covered": [], "size_bytes": full.stat().st_size,
                        "updated_at": datetime.fromtimestamp(full.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
                    })
        return entries

    def invalidate(self, template_name: Optional[str] = None, hub_id: Optional[int] = None) -> None:
        """Удаляет кэш шаблона (и, если задан hub_id, только этого хаба)."""
        if template_name is None:
            if hub_id is not None:
                raise ValueError("hub_id без имени шаблона не имеет смысла")
            self.clear()
            return
        tdir = self._root / template_name
        if hub_id is None:
            with self._tree_lock:
                shutil.rmtree(tdir, ignore_errors=True)
            return
        key = f"{template_name}:{int(hub_id)}"
        with self.locked(key):
            with self._tree_lock:
                for suffix in (".json", ".parquet"):  # сначала покрытие, потом данные
                    _unlink(tdir / f"hub_{int(hub_id)}{suffix}")

    def clear(self) -> None:
        with self._tree_lock:
            shutil.rmtree(self._root, ignore_errors=True)
