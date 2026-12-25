# ADR-0005: Упаковка Streamlit в локальное приложение (PyInstaller)

- **Статус:** принято; macOS `.app` собрана и проверена, `.exe` для Windows
  собирается той же спецификацией на Windows-машине
- **Дата:** 2026-12-24
- **Требование ТЗ:** п. 1 (запуск Streamlit как локального исполняемого
  приложения), п. 2 (PyInstaller), п. 5.1

## Контекст

ТЗ требует запускать Streamlit-приложение как локальный исполняемый файл
(`.exe` в формулировке ТЗ). Нюансы:

- `streamlit run app/ui/main.py` — это CLI, который в обычном режиме запускает
  Python-процесс; внутри frozen-приложения перезапуск интерпретатора невозможен.
- Streamlit читает с диска статический фронтенд (`streamlit/static`), а скрипты
  страниц (`main.py`, `views/*.py`) — по путям, переданным в `st.Page`.
- `app/sql/templates/*.sql`, `packages.json` и `.env` тоже нужны на диске.
- Каталог установленного приложения (`.app` на macOS, `Program Files` на Windows,
  временный `_MEIPASS` у `--onefile`) может быть только для чтения; кэш и
  пользовательский `.env` должны лежать в профиле пользователя.
- Некоторые зависимости импортируются динамически и не видны статическому анализу
  PyInstaller: фронтенд Streamlit, диалекты `sqlglot`
  (`importlib.import_module("sqlglot.dialects.postgres")`), движок parquet
  `pyarrow`, метаданные версии Streamlit (`importlib.metadata`).

## Решение

Сборка через **PyInstaller 6.22.3** в режиме **onedir + app bundle** (`COLLECT` +
`BUNDLE`) по спецификации `hub_analytics.spec`; точка входа — `launcher.py`.
На macOS результат — `dist/HubAnalytics.app` (аналог `.exe`), на Windows та же
спецификация даёт папку `dist/HubAnalytics/HubAnalytics.exe` (`BUNDLE`
игнорируется).

### Точка входа `launcher.py`

1. Определяет каталог встроенных файлов: `sys._MEIPASS` для frozen-сборки,
   каталог `launcher.py` при обычном запуске; добавляет его в `sys.path`.
2. Определяет пользовательский каталог данных `APP_DATA_DIR`:
   - Windows: `%APPDATA%\HubAnalytics`;
   - macOS: `~/Library/Application Support/HubAnalytics`;
   - Linux: `$XDG_DATA_HOME/HubAnalytics` или `~/.local/share/HubAnalytics`.
   Задаёт `CACHE_DIR = <data>/cache`, при первом запуске копирует встроенный `.env`
   в `<data>/.env` (не перезаписывая существующий — его можно редактировать без
   пересборки).
3. Запускает Streamlit **в том же процессе**: импортирует
   `streamlit.web.cli` и подменяет `sys.argv` на
   `["streamlit", "run", <bundle>/app/ui/main.py, "--global.developmentMode=false",
   "--server.headless=...", "--server.port", STREAMLIT_PORT,
   "--browser.gatherUsageStats=false", "--server.fileWatcherType=none"]`, затем
   вызывает `stcli.main()`. Никакого порождения нового Python-процесса.
4. В `console=False` (windowed) stderr не виден, поэтому необработанные исключения
   пишутся в `<data>/launcher.log`.
5. Встроенный самоконтроль: при `HUB_ANALYTICS_SMOKE_TEST=1` launcher до старта
   сервера прогоняет проверку frozen-сборки (загрузка шаблонов/пакетов, запрос
   через пул, инкрементальный кэш, full-шаблон, экспорт CSV/XLSX/ZIP, `AppTest`
   для `main.py`) и пишет отчёт в `HUB_ANALYTICS_SMOKE_REPORT` (код возврата 0/1).

### Что и как попадает в сборку (`hub_analytics.spec`)

- `collect_all("streamlit")` — пакет целиком: модули, `static/` (JS/CSS фронтенда),
  бинарные данные; `copy_metadata("streamlit")` — для `importlib.metadata.version`.
- `collect_all("sqlglot")` — диалекты загружаются по имени, без этого сборка
  падала на первом же запросе с `ModuleNotFoundError: No module named
  'sqlglot.dialects.postgres'`.
- `hiddenimports`: модули `app.*`, `pyarrow`, `pyarrow.parquet`, `pyarrow.lib`.
- **Data files:** `app/ui/main.py`, `app/ui/__init__.py`, `app/ui/state.py`,
  `app/ui/views/*.py` (Streamlit читает скрипты страниц с диска);
  `app/sql/templates/` (SQL и `packages.json`) в `app/sql/templates`;
  `.env` в корень бандла.
- Исключены лишние тяжёлые пакеты: `tkinter`, `matplotlib`, `pytest`, `IPython`,
  `jupyter`, `notebook`.
- `EXE(..., exclude_binaries=True, console=False)`, `COLLECT(...)`,
  `BUNDLE(..., name="HubAnalytics.app", bundle_identifier=...)`.

### Почему onedir, а не onefile

`--onefile` распаковывает всё содержимое во временный `_MEIPASS` при **каждом**
запуске (долгий старт для ~240 МБ), а на Windows чаще ложно срабатывает
антивирус. `onedir` стартует сразу; `.app` на macOS — это и есть бандл-каталог.
Кэш и `.env` в любом случае вынесены в профиль пользователя.

### Почему `--windowed`/`console=False`

Пользователь запускает приложение двойным кликом, терминал не нужен. Для
отладки можно собрать с `console=True` или смотреть `launcher.log`. Сервер
слушает localhost (`STREAMLIT_PORT`, по умолчанию 8501) и открывает UI в
браузере (штатное поведение Streamlit при `headless=false`,
`STREAMLIT_HEADLESS=true` отключает открытие браузера).

## Последствия

- Сборка: `.venv/bin/pyinstaller --noconfirm --clean hub_analytics.spec`
  (~40 с), результат `dist/HubAnalytics.app` (~243 МБ на macOS arm64) и
  промежуточный `dist/HubAnalytics/`.
- Проверено на macOS (Apple Silicon, Python 3.12):
  - `HUB_ANALYTICS_SMOKE_TEST=1` внутри `.app` → `ok=True` (8 шаблонов, 4 пакета,
    первый запрос 1 обращение к БД, повторный — 0 и `cache_only=True`,
    экспорт CSV/XLSX/ZIP, `AppTest` без исключений);
  - живой сервер отвечает `200` на `/`, `/_stcore/health` → `ok`;
  - `codesign --verify --deep --strict` проходит (ad-hoc подпись).
- **PostgreSQL не входит в сборку**: это внешний сервис (в проекте — Docker
  Compose, `asterix_postgres`). Приложение ожидает доступный сервер по адресу из
  `.env`; при недоступности UI показывает ошибку подключения.
- Сборка платформозависима: PyInstaller не кросс-компилирует. Для `.exe` нужно
  запустить ту же команду на Windows с тем же `requirements.txt`; для Intel-мака —
  собрать на Intel (у pandas/pyarrow нет universal2-колёс).
- Подпись ad-hoc: на другом Mac при первом открытии Gatekeeper попросит
  подтверждение (ПКМ → «Открыть»), либо нужна подпись Developer ID и нотаризация.
- При изменении состава страниц/шаблонов нужно обновлять список data files в
  spec (шаблоны кладутся каталогом, страницы перечислены явно).

## Рассмотренные альтернативы

- **`streamlit run` + `.bat`/`.command`-скрипт или ярлык.** Не является
  самодостаточным исполняемым файлом, требует установленного Python и venv.
- **`--onefile`.** Медленный старт, распаковка ~240 МБ на каждый запуск,
  ложные срабатывания антивирусов; выбран onedir.
- **Nuitka / cx_Freeze.** Nuitka компилирует Python в C (долгая сборка, сложнее
  с динамическими импортами Streamlit/sqlglot); cx_Freeze менее распространён.
  PyInstaller прямо указан в ТЗ.
- **Нативное окно (pywebview/Electron/Tauri).** Даёт отдельное окно вместо
  вкладки браузера, но это лишняя зависимость и отдельная тема; текущее решение
  соответствует «Streamlit как локальное приложение». При необходимости
  добавляется обёрткой вокруг localhost-сервера без изменения логики.
- **Docker-образ с Streamlit.** Требует Docker у пользователя и не является
  локальным исполняемым приложением.
