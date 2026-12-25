"""Настройки приложения: читаются из .env и переменных окружения."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = field(repr=False)  # пароль не попадает в repr и логи
    pool_min: int = 1
    pool_max: int = 5
    statement_timeout_ms: int = 30_000
    connect_timeout_s: int = 5
    cache_dir: str = str(BASE_DIR / "cache")
    max_date_range_days: int = 366
    fresh_days: int = 1
    max_rows: int = 500_000

    def connect_kwargs(self) -> dict:
        """Параметры для psycopg2.connect."""
        return {
            "host": self.db_host,
            "port": self.db_port,
            "dbname": self.db_name,
            "user": self.db_user,
            "password": self.db_password,
            "connect_timeout": self.connect_timeout_s,
            # таймаут и search_path действуют на каждое соединение пула.
            # search_path зафиксирован, чтобы неквалифицированные имена таблиц
            # не могли разрешиться в чужую схему.
            "options": (
                f"-c statement_timeout={self.statement_timeout_ms} "
                "-c search_path=pg_catalog,public"
            ),
        }


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Не задана обязательная переменная окружения {name}")
    return value


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} должно быть целым числом, получено {raw!r}") from None


def _load_env() -> None:
    """Переменные окружения имеют приоритет над .env.

    Для frozen-сборки launcher задаёт APP_DATA_DIR: сначала читается
    пользовательский .env из каталога данных (его можно редактировать),
    затем встроенный .env рядом с приложением.
    """
    candidates: list[Path] = []
    app_data = os.getenv("APP_DATA_DIR", "").strip()
    if app_data:
        candidates.append(Path(app_data) / ".env")
    candidates.append(BASE_DIR / ".env")
    for path in candidates:
        load_dotenv(path, override=False)


def load_settings() -> Settings:
    _load_env()
    settings = Settings(
        db_host=os.getenv("DB_HOST", "localhost"),
        db_port=_int("DB_PORT", 5432),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        pool_min=_int("POOL_MIN", 1),
        pool_max=_int("POOL_MAX", 5),
        statement_timeout_ms=_int("STATEMENT_TIMEOUT_MS", 30_000),
        connect_timeout_s=_int("CONNECT_TIMEOUT_S", 5),
        cache_dir=os.getenv("CACHE_DIR") or str(BASE_DIR / "cache"),
        max_date_range_days=_int("MAX_DATE_RANGE_DAYS", 366),
        fresh_days=_int("FRESH_DAYS", 1),
        max_rows=_int("MAX_ROWS", 500_000),
    )
    if settings.pool_min < 1 or settings.pool_min > settings.pool_max:
        raise ValueError("Должно выполняться 1 <= POOL_MIN <= POOL_MAX")
    if settings.statement_timeout_ms <= 0:
        raise ValueError("STATEMENT_TIMEOUT_MS должно быть больше 0")
    if settings.connect_timeout_s <= 0:
        raise ValueError("CONNECT_TIMEOUT_S должно быть больше 0")
    if settings.max_date_range_days < 1:
        raise ValueError("MAX_DATE_RANGE_DAYS должно быть не меньше 1")
    if settings.fresh_days < 0:
        raise ValueError("FRESH_DAYS не может быть отрицательным")
    if settings.max_rows < 1:
        raise ValueError("MAX_ROWS должно быть не меньше 1")
    return settings
