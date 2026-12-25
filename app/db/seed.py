"""Генератор синтетических данных.

Запуск:  python -m app.db.seed --days 365 --reset
"""
import argparse
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from psycopg2.extras import execute_values

from app.config import load_settings
from app.db.pool import ConnectionPool

REGIONS = ["Север", "Юг", "Восток", "Запад", "Центр"]
SYSTEMS = ["wms", "erp", "crm"]  # внешние системы, у которых свои ID хабов

# Категории с вложенностью: корень -> листья. Метрики пишем только на листья.
CATEGORY_TREE = {
    "Электроника": ["Телефоны", "Ноутбуки", "Аксессуары"],
    "Одежда": ["Верхняя одежда", "Обувь", "Белье"],
    "Продукты": ["Бакалея", "Напитки", "Заморозка"],
    "Дом и сад": ["Мебель", "Инструменты", "Декор"],
}


# ---------------------------------------------------------------- хабы ---
def generate_hubs(n: int = 40, seed: int = 42) -> list[dict]:
    """Хабы: код HB-XX, регион, 1-3 внешних ID (уникальных внутри системы)."""
    rng = np.random.default_rng(seed)
    next_id = {s: 40_000 + i * 10_000 for i, s in enumerate(SYSTEMS)}
    per_region: dict[str, int] = {}
    hubs = []
    for i in range(1, n + 1):
        region = REGIONS[(i - 1) % len(REGIONS)]
        per_region[region] = per_region.get(region, 0) + 1
        ext_ids = []
        for _ in range(int(rng.integers(1, 4))):  # 1..3 ID
            system = SYSTEMS[int(rng.integers(0, len(SYSTEMS)))]
            next_id[system] += int(rng.integers(1, 50))
            ext_ids.append((system, next_id[system]))
        hubs.append({
            "hub_code": f"HB-{i:02d}",
            "hub_name": f"Склад {region} №{per_region[region]}",
            "region": region,
            "external_ids": ext_ids,
        })
    return hubs


# ------------------------------------------------------------- метрики ---
def _base_frame(hub_ids, category_ids, date_from: date, date_to: date, seed: int):
    """Сетка (хаб, дата, категория) с ожидаемыми значениями без шума.

    Одна и та же функция питает и факт, и план, поэтому при одинаковом seed
    план согласован с фактом.
    """
    rng = np.random.default_rng(seed)
    dates = pd.date_range(date_from, date_to, freq="D")
    df = pd.MultiIndex.from_product(
        [hub_ids, dates, category_ids], names=["hub_id", "metric_date", "category_id"]
    ).to_frame(index=False)

    hub_scale = dict(zip(hub_ids, rng.lognormal(0.0, 0.35, len(hub_ids))))
    cat_scale = dict(zip(category_ids, rng.uniform(0.5, 1.5, len(category_ids))))
    cat_price = dict(zip(category_ids, rng.uniform(8, 120, len(category_ids))))
    weekday_factor = np.array([1.1, 1.1, 1.05, 1.0, 1.15, 0.8, 0.7])  # пн..вс

    t = (df["metric_date"] - dates[0]).dt.days.to_numpy()
    trend = 1.0 + 0.15 * t / max(len(dates) - 1, 1)  # плавный рост до +15%
    df["expected_orders"] = (
        40.0
        * df["hub_id"].map(hub_scale).to_numpy()
        * df["category_id"].map(cat_scale).to_numpy()
        * weekday_factor[df["metric_date"].dt.day_of_week.to_numpy()]
        * trend
    )
    df["avg_price"] = df["category_id"].map(cat_price).to_numpy()
    return df


def generate_metrics(hub_ids, category_ids, date_from, date_to, seed=42) -> pd.DataFrame:
    """Факт. Гарантии: items_shipped >= order_count, все значения >= 0."""
    df = _base_frame(hub_ids, category_ids, date_from, date_to, seed)
    rng = np.random.default_rng(seed + 1)
    n = len(df)

    orders = rng.poisson(df["expected_orders"].to_numpy()) # Генерация заказов по распределению Пуассона
    items = orders + rng.poisson(orders * 0.8)  # в заказе в среднем ~1.8 шт.
    price_noise = rng.lognormal(0.0, 0.1, n)
    order_sum = np.round(items * df["avg_price"].to_numpy() * price_noise, 2)

    out = df[["hub_id", "metric_date", "category_id"]].copy()
    out["metric_date"] = out["metric_date"].dt.date
    out["order_count"] = orders
    out["order_sum"] = order_sum
    out["items_shipped"] = items
    return out


def generate_targets(hub_ids, category_ids, date_from, date_to, seed=42) -> pd.DataFrame:
    """План: ожидаемый уровень +5%, без шума."""
    df = _base_frame(hub_ids, category_ids, date_from, date_to, seed)
    orders_t = np.ceil(df["expected_orders"].to_numpy() * 1.05)
    items_t = np.ceil(orders_t * 1.8)

    out = df[["hub_id", "metric_date", "category_id"]].copy()
    out = out.rename(columns={"metric_date": "target_date"})
    out["target_date"] = out["target_date"].dt.date
    out["order_count_target"] = orders_t.astype(int)
    out["order_sum_target"] = np.round(items_t * df["avg_price"].to_numpy(), 2)
    out["items_shipped_target"] = items_t.astype(int)
    return out


# ------------------------------------------------------------- запись ----
def _rows(df: pd.DataFrame) -> list[tuple]:
    """DataFrame -> список кортежей из чистых Python-типов (psycopg2 не знает numpy)."""
    return list(df.astype(object).itertuples(index=False, name=None))

# вставка 
def bulk_insert(cur, table: str, df: pd.DataFrame, page_size: int = 5000) -> None:
    cols = ", ".join(df.columns)
    execute_values(
        cur, f"INSERT INTO {table} ({cols}) VALUES %s", _rows(df), page_size=page_size
    )

#находит файл с sql скриптом и выполняет
def apply_schema(cur) -> None:
    cur.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))

#очистка перед генерацией 
def reset_tables(cur) -> None:
    cur.execute(
        "TRUNCATE hub_targets, metrics_daily, hubs_external_ids, categories, hubs "
        "RESTART IDENTITY CASCADE"
    )


def insert_hubs(cur, hubs: list[dict]) -> list[int]:
    hub_ids, ext_rows = [], []
    for h in hubs:
        cur.execute(
            "INSERT INTO hubs (hub_code, hub_name, region) VALUES (%s, %s, %s) "
            "RETURNING hub_id",
            (h["hub_code"], h["hub_name"], h["region"]),
        )
        hub_id = cur.fetchone()[0]
        hub_ids.append(hub_id)
        ext_rows += [(hub_id, system, ext_id) for system, ext_id in h["external_ids"]]
    execute_values(
        cur,
        "INSERT INTO hubs_external_ids (hub_id, system_name, external_id) VALUES %s",
        ext_rows,
    )
    return hub_ids


def insert_categories(cur) -> list[int]:
    """Вставляет дерево, возвращает id ЛИСТОВЫХ категорий."""
    leaf_ids = []
    for root, leaves in CATEGORY_TREE.items():
        cur.execute(
            "INSERT INTO categories (category_name) VALUES (%s) RETURNING category_id",
            (root,),
        )
        root_id = cur.fetchone()[0]
        for leaf in leaves:
            cur.execute(
                "INSERT INTO categories (category_name, parent_category_id) "
                "VALUES (%s, %s) RETURNING category_id",
                (leaf, root_id),
            )
            leaf_ids.append(cur.fetchone()[0])
    return leaf_ids


# ----------------------------------------------------------------- CLI ---
def main() -> None:
    parser = argparse.ArgumentParser(description="Заполнение БД синтетическими данными")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--hubs", type=int, default=40)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--end-date", type=date.fromisoformat,
                        default=date.today() - timedelta(days=1),
                        help="последняя дата, YYYY-MM-DD (по умолчанию вчера)")
    parser.add_argument("--reset", action="store_true", help="очистить таблицы перед заливкой")
    args = parser.parse_args()

    date_to = args.end_date
    date_from = date_to - timedelta(days=args.days - 1)

    pool = ConnectionPool(load_settings())
    try:
        with pool.connection(commit=True) as conn, conn.cursor() as cur:
            apply_schema(cur)
            if args.reset:
                reset_tables(cur)
            cur.execute("SELECT count(*) FROM hubs")
            if cur.fetchone()[0] > 0:
                raise SystemExit("В таблице hubs уже есть данные. Запустите с --reset.")

            hub_ids = insert_hubs(cur, generate_hubs(args.hubs, args.seed))
            cat_ids = insert_categories(cur)

            metrics = generate_metrics(hub_ids, cat_ids, date_from, date_to, args.seed)
            targets = generate_targets(hub_ids, cat_ids, date_from, date_to, args.seed)
            bulk_insert(cur, "metrics_daily", metrics)
            bulk_insert(cur, "hub_targets", targets)

        print(f"Готово: хабов {len(hub_ids)}, категорий-листьев {len(cat_ids)}, "
              f"период {date_from}..{date_to}, строк metrics_daily {len(metrics)}")
    finally:
        pool.close_all()


if __name__ == "__main__":
    main()