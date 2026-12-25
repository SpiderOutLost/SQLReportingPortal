# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec для macOS (.app) / Windows (.exe) / Linux.

Сборка:  pyinstaller --noconfirm --clean hub_analytics.spec
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, copy_metadata

ROOT = Path(SPECPATH).resolve()

# Streamlit подгружает фронтенд и часть модулей динамически, поэтому
# собираем пакет целиком (данные + подмодули) и добавляем его метаданные
# (streamlit.version читает importlib.metadata.version("streamlit")).
st_datas, st_binaries, st_hiddenimports = collect_all("streamlit")
# sqlglot подгружает диалекты (sqlglot.dialects.postgres) через importlib по имени,
# статический анализ их не видит — собираем пакет целиком.
sq_datas, sq_binaries, sq_hiddenimports = collect_all("sqlglot")

# Исходники страниц Streamlit читает с диска (streamlit run <path>),
# поэтому main.py и views/*.py кладём как data files, а не только в PYZ.
ui_files = [
    (str(ROOT / "app" / "ui" / "main.py"), "app/ui"),
    (str(ROOT / "app" / "ui" / "__init__.py"), "app/ui"),
    (str(ROOT / "app" / "ui" / "state.py"), "app/ui"),
]
ui_files += [
    (str(p), "app/ui/views")
    for p in sorted((ROOT / "app" / "ui" / "views").glob("*.py"))
]

datas = [
    *st_datas,
    *sq_datas,
    *copy_metadata("streamlit"),
    *ui_files,
    # SQL-шаблоны и пакеты: state.catalog() ищет их рядом с template_loader.py
    (str(ROOT / "app" / "sql" / "templates"), "app/sql/templates"),
    # Встроенный .env (launcher скопирует его в пользовательский каталог)
    (str(ROOT / ".env"), "."),
]

hiddenimports = [
    *st_hiddenimports,
    *sq_hiddenimports,
    "app.config",
    "app.cache.store",
    "app.cache.intervals",
    "app.db.pool",
    "app.loader.incremental",
    "app.loader.orchestrator",
    "app.sql.formatter",
    "app.sql.safety",
    "app.sql.template_loader",
    "app.export.exporters",
    "app.ui.state",
    # pandas подгружает parquet-движок динамически по строке engine="pyarrow"
    "pyarrow",
    "pyarrow.parquet",
    "pyarrow.lib",
]

a = Analysis(
    [str(ROOT / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=st_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pytest",
        "IPython",
        "jupyter",
        "notebook",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HubAnalytics",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # True — если нужно видеть окно терминала с логами
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="HubAnalytics",
)

app = BUNDLE(
    coll,
    name="HubAnalytics.app",
    icon=None,
    bundle_identifier="com.example.hubanalytics",
    info_plist={
        "NSHighResolutionCapable": True,
        "CFBundleDisplayName": "Hub Analytics",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1.0.0",
    },
)
