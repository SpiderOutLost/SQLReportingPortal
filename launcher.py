"""Точка входа для PyInstaller: запускает Streamlit-приложение.

В обычном режиме: streamlit run app/ui/main.py
В сборке (.app/.exe): launcher находит встроенные файлы (templates, ui,
streamlit static) в sys._MEIPASS, задаёт пользовательский каталог для кэша
и .env и запускает Streamlit тем же CLI.
"""
from __future__ import annotations

import os
import shutil
import sys
import traceback
from pathlib import Path


def _bundle_dir() -> Path:
    if getattr(sys, "frozen", False):
        # onedir .app: .../Contents/Frameworks, onefile: временный каталог
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def _user_data_dir() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA") or Path.home()) / "HubAnalytics"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / "HubAnalytics"
    else:
        base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
        root = Path(base) / "HubAnalytics"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _prepare_env(bundle: Path, data: Path) -> None:
    # Кэш и пользовательский .env — вне .app (bundle может быть read-only,
    # а .env нужно редактировать без пересборки).
    os.environ.setdefault("APP_DATA_DIR", str(data))
    os.environ.setdefault("CACHE_DIR", str(data / "cache"))
    if getattr(sys, "frozen", False):
        bundled = bundle / ".env"
        target = data / ".env"
        if bundled.exists() and not target.exists():
            shutil.copyfile(bundled, target)


def _smoke_test(main_script: Path, data: Path) -> int | None:
    """Диагностика frozen-сборки: HUB_ANALYTICS_SMOKE_TEST=1."""
    if os.environ.get("HUB_ANALYTICS_SMOKE_TEST") != "1":
        return None
    report = Path(os.environ.get("HUB_ANALYTICS_SMOKE_REPORT", data / "smoke_report.txt"))
    lines: list[str] = []
    ok = False
    cache_dir = data / "smoke_cache"
    try:
        from datetime import timedelta

        from app.cache.store import CacheStore
        from app.config import load_settings
        from app.db.pool import ConnectionPool
        from app.export.exporters import to_csv_bytes, to_excel_bytes, to_zip_bytes
        from app.loader.incremental import fetch_from_db, load_template
        from app.sql.template_loader import DEFAULT_TEMPLATES_DIR, load_packages, load_templates

        settings = load_settings()
        templates = load_templates(DEFAULT_TEMPLATES_DIR)
        packages = load_packages(DEFAULT_TEMPLATES_DIR / "packages.json", templates)
        pool = ConnectionPool(settings)
        try:
            hubs_df = fetch_from_db("SELECT hub_id FROM hubs ORDER BY hub_id", {}, pool)
            bounds = fetch_from_db(
                "SELECT min(metric_date) AS a, max(metric_date) AS b FROM metrics_daily", {}, pool
            )
            hubs = [int(x) for x in hubs_df["hub_id"].tolist()[:2]]
            a, b = bounds.loc[0, "a"], bounds.loc[0, "b"]
            b = min(b, a + timedelta(days=9))

            shutil.rmtree(cache_dir, ignore_errors=True)
            cache = CacheStore(cache_dir, fresh_days=settings.fresh_days)
            t_inc = templates["hub_daily_summary"]
            r1 = load_template(t_inc, hubs, a, b, cache, pool, max_rows=settings.max_rows)
            r2 = load_template(t_inc, hubs, a, b, cache, pool, max_rows=settings.max_rows)
            t_full = templates["running_orders"]
            r3 = load_template(t_full, hubs, a, b, cache, pool, max_rows=settings.max_rows)

            csv, xlsx, z = (
                to_csv_bytes(r1.df),
                to_excel_bytes({"t": r1.df}),
                to_zip_bytes({"t": r1.df}),
            )
            lines += [
                f"templates={len(templates)} packages={sorted(packages)}",
                f"period={a}..{b} hubs={hubs}",
                f"inc first rows={len(r1.df)} db_queries={r1.db_queries_count}",
                f"inc second rows={len(r2.df)} db_queries={r2.db_queries_count} "
                f"cache_only={r2.from_cache_only}",
                f"full running_orders rows={len(r3.df)} db_queries={r3.db_queries_count}",
                f"exports csv={len(csv)} xlsx={len(xlsx)} zip={len(z)}",
            ]
            ok = (
                len(r1.df) > 0
                and r1.db_queries_count >= 1
                and r2.from_cache_only
                and len(r3.df) > 0
            )
        finally:
            pool.close_all()

        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file(str(main_script), default_timeout=120).run()
        ui_errors = [str(e.value) for e in at.exception]
        lines.append(f"ui titles={[t.value for t in at.title]} errors={ui_errors}")
        ok = ok and not ui_errors
    except Exception:
        lines.append(traceback.format_exc())
        ok = False
    finally:
        shutil.rmtree(cache_dir, ignore_errors=True)

    report.write_text("\n".join(lines) + f"\nok={ok}\n", encoding="utf-8")
    return 0 if ok else 1


def main() -> int:
    bundle = _bundle_dir()
    if str(bundle) not in sys.path:
        sys.path.insert(0, str(bundle))
    data = _user_data_dir()
    _prepare_env(bundle, data)

    main_script = bundle / "app" / "ui" / "main.py"
    smoke = _smoke_test(main_script, data)
    if smoke is not None:
        return smoke

    port = os.environ.get("STREAMLIT_PORT", "8501")
    headless = os.environ.get("STREAMLIT_HEADLESS", "false")

    from streamlit.web import cli as stcli

    sys.argv = [
        "streamlit", "run", str(main_script),
        "--global.developmentMode=false",
        f"--server.headless={headless}",
        "--server.port", port,
        "--browser.gatherUsageStats=false",
        "--server.fileWatcherType=none",
    ]
    return int(stcli.main() or 0)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        # В windowed-режиме (.app) stderr не виден — пишем traceback в лог.
        log_path = _user_data_dir() / "launcher.log"
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(traceback.format_exc() + "\n")
        raise
