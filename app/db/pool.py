"""Потокобезопасный пул соединений к PostgreSQL."""
import threading
from contextlib import contextmanager
from typing import Any, Iterator

import psycopg2
from psycopg2 import pool as pg_pool

from app.config import Settings


class PoolTimeoutError(RuntimeError):
    """Не удалось получить соединение за отведённое время."""


class ConnectionPool:
    """Обёртка над ThreadedConnectionPool.

    ThreadedConnectionPool защищён lock'ом, но при исчерпании пула сразу
    бросает PoolError. Поэтому добавлен семафор на pool_max: лишние потоки
    ждут своей очереди, а не падают.
    """

    def __init__(self, settings: Settings, acquire_timeout: float = 30.0):
        self._settings = settings
        self._acquire_timeout = acquire_timeout
        self._pool = pg_pool.ThreadedConnectionPool(
            settings.pool_min, settings.pool_max, **settings.connect_kwargs()
        )
        self._slots = threading.BoundedSemaphore(settings.pool_max)

    # --- внутренние помощники -------------------------------------------
    @staticmethod
    def _is_alive(conn) -> bool:
        if conn.closed:
            return False
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.rollback()  # закрываем транзакцию, открытую проверкой
            return True
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            return False

    def _get_live_connection(self):
        """Берёт соединение из пула; мёртвые выбрасывает и берёт новое."""
        for _ in range(self._settings.pool_max + 1):
            conn = self._pool.getconn()
            if self._is_alive(conn):
                return conn
            self._pool.putconn(conn, close=True)  # закрыть и убрать из пула
        raise psycopg2.OperationalError("Не удалось получить живое соединение")

    # --- публичный API --------------------------------------------------
    @contextmanager
    def connection(self, commit: bool = False) -> Iterator[Any]:
        """Выдаёт соединение и ГАРАНТИРОВАННО возвращает его в пул.

        commit=False: по выходу делается rollback (для чтения достаточно).
        commit=True: при успехе commit, при ошибке rollback.

        Единственная точка выполнения SQL — app.loader.incremental.fetch_from_db:
        пул сам по себе запросы не выполняет, чтобы нельзя было обойти SQL-safety.
        """
        if not self._slots.acquire(timeout=self._acquire_timeout):
            raise PoolTimeoutError(
                f"Нет свободных соединений за {self._acquire_timeout} с"
            )
        conn = None
        try:
            conn = self._get_live_connection()
            try:
                yield conn
                if commit:
                    conn.commit()
                else:
                    conn.rollback()
            except BaseException:
                if not conn.closed:
                    try:
                        conn.rollback()
                    except psycopg2.Error:
                        # rollback сломанного соединения не должен маскировать исходную ошибку
                        conn.close()
                raise
        finally:
            if conn is not None:
                self._pool.putconn(conn, close=bool(conn.closed))
            self._slots.release()

    def close_all(self) -> None:
        self._pool.closeall()
