# Аналитика хабов — тестовое задание «Python / Data Engineer»

Локальный инструмент для аналитиков сети региональных складских хабов:
выбор набора SQL-шаблонов (пакет), хабов и периода → выполнение → просмотр таблиц →
повторное открытие без обращения к БД → догрузка только недостающих дат и хабов →
экспорт в CSV / Excel / ZIP → запуск как локального приложения (PyInstaller).

## Стек

- Python 3.12, Streamlit
- PostgreSQL 16 (Docker Compose), `psycopg2-binary`
- `pandas`, `pyarrow` (parquet-кэш), `numpy` (генератор данных)
- `sqlglot` + `sqlparse` (SQL-safety и шаблоны)
- `python-dotenv` (конфигурация), `openpyxl` (Excel)
- `pytest` (тесты), `PyInstaller` (сборка локального приложения)

## Быстрый старт

```bash
python3.12 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

docker compose up -d                 # PostgreSQL 16 на localhost:5432
python -m app.db.seed --days 365 --reset

streamlit run app/ui/main.py         # http://localhost:8501
```

На macOS в этом проекте готовое окружение — `.venv/bin/python` и `.venv/bin/streamlit`.

## Конфигурация

Переменные читаются из `.env` в корне; переменные окружения имеют приоритет.
В собранном приложении сначала читается `.env` из каталога данных пользователя,
затем встроенный.

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `DB_HOST` | `localhost` | адрес PostgreSQL |
| `DB_PORT` | `5432` | порт |
| `DB_NAME` | — (обязательно) | имя БД |
| `DB_USER` | — (обязательно) | пользователь |
| `DB_PASSWORD` | — (обязательно) | пароль (не печатается в `repr`) |
| `POOL_MIN` / `POOL_MAX` | `1` / `5` | размер пула соединений |
| `STATEMENT_TIMEOUT_MS` | `30000` | таймаут запроса (выставляется на соединении) |
| `CONNECT_TIMEOUT_S` | `5` | таймаут подключения |
| `CACHE_DIR` | `<корень проекта>/cache` | каталог файлового кэша |
| `MAX_DATE_RANGE_DAYS` | `366` | максимальная длина периода |
| `FRESH_DAYS` | `1` | сколько последних дней не кэшируется |
| `MAX_ROWS` | `500000` | лимит строк результата |

Демонстрационные значения `.env` соответствуют `docker-compose.yaml`
(`app_user` / `app_password` / `asterix_db`).

## Как пользоваться

- **Запросы** — выбрать пакет (`base`, `plan_fact`, `analytics`, `all`), при желании
  изменить набор шаблонов, отфильтровать хабы по регионам или отметить все, выбрать
  период и нажать «Выполнить». Показываются метрики: запросов к БД, строк из кэша,
  строк из БД, время; результаты — по вкладкам на шаблон.
- **Экспорт** — выбрать таблицы и формат (ZIP с CSV, Excel, CSV для одной таблицы),
  нажать «Подготовить файл», затем «Скачать».
- **Кэш** — список записей с размером и временем обновления; удаление кэша
  выбранного шаблона или всего кэша.

## Кэш

- Для incremental-шаблонов кэш хранится по хабам: `hub_<id>.parquet` + `hub_<id>.json`
  с покрытыми интервалами дат. При запросе периода из кэша берутся покрытые части,
  из БД догружаются только «дыры» (соседние/пересекающиеся периоды не пересчитываются;
  хабы с одинаковой дырой догружаются одним запросом).
- Шаблоны с оконными функциями (`region_hub_rank`, `running_orders`) помечены
  `cache_mode: full` и кэшируются только для точного периода и набора хабов.
- Последние `FRESH_DAYS` дней не кэшируются (данные ещё могут измениться).
- Изменение SQL шаблона меняет его отпечаток и обесценивает старый кэш.
- Запись атомарная (временный файл + `os.replace`), повреждённые файлы кэша
  обнаруживаются и перезагружаются из БД.

Подробно — [ADR-0004](docs/adr/0004-incremental-cache.md).

## SQL-safety

Пользовательский SQL проходит `sqlparse` (очистка комментариев, разбиение) и
`sqlglot` (AST диалекта PostgreSQL): допускается ровно одна инструкция, только
`SELECT`-подобный запрос, только разрешённые таблицы (`hubs`, `hubs_external_ids`,
`categories`, `metrics_daily`, `hub_targets`) и схема `public`, запрещены
изменяющие узлы и опасные функции. Значения передаются только bind-параметрами.
Дополнительно: `SET TRANSACTION READ ONLY`, `statement_timeout`, `MAX_ROWS`.
Подробно — [ADR-0003](docs/adr/0003-sql-safety.md).

## Данные и шаблоны

`python -m app.db.seed --days 365 --reset` создаёт 40 хабов (5 регионов, внешние ID
в системах `wms`/`erp`/`crm`), дерево из 4 корневых и 12 листовых категорий,
`metrics_daily` и `hub_targets` за 365 дней (детерминированно от `--seed`).

Восемь шаблонов в `app/sql/templates/`: `daily_totals` (простая выборка),
`hub_daily_summary` (JOIN + GROUP BY), `category_daily` (CTE + JOIN),
`plan_vs_fact` (JOIN трёх таблиц), `plan_fact_union` (UNION ALL в CTE),
`category_tree_totals` (рекурсивный CTE), `region_hub_rank` (оконная функция RANK),
`running_orders` (накопительная сумма и скользящее среднее). Подробно —
[ADR-0007](docs/adr/0007-data-model-and-generator.md).

## Тесты

```bash
python -m pytest -q                         # все тесты (208)
python -m pytest -m "not integration" -q    # только unit (БД не нужна)
python -m pytest -m integration -q          # против запущенной PostgreSQL с данными
```

Интеграционные тесты (5 сценариев) требуют запущенный `docker compose up -d` и
заполненную БД; если БД недоступна — они пропускаются. Покрыты: интервалы и кэш,
загрузчик (инкрементальная догрузка, single-flight, свежие дни, битые файлы),
оркестратор, SQL-safety, шаблоны, форматтер, экспортёры, конфигурация, пул и
read-only транзакция на реальной БД.

## Сборка локального приложения (PyInstaller)

Спецификация `hub_analytics.spec`, точка входа `launcher.py`.

```bash
# macOS: получится dist/HubAnalytics.app
pyinstaller --noconfirm --clean hub_analytics.spec
open dist/HubAnalytics.app

# Windows (запускать на Windows): получится dist\HubAnalytics\HubAnalytics.exe
pyinstaller --noconfirm --clean hub_analytics.spec
dist\HubAnalytics\HubAnalytics.exe
```

- В сборку входят Streamlit (фронтенд и метаданные), `sqlglot` целиком (диалекты
  загружаются динамически), `pyarrow`, страницы UI (Streamlit читает их с диска),
  SQL-шаблоны и `.env`.
- Пользовательские данные (кэш, редактируемый `.env`, `launcher.log`) лежат вне
  бандла: `~/Library/Application Support/HubAnalytics` на macOS,
  `%APPDATA%\HubAnalytics` на Windows.
- Порт регулируется `STREAMLIT_PORT` (по умолчанию 8501);
  `STREAMLIT_HEADLESS=true` — не открывать браузер.
- Самопроверка frozen-сборки (БД должна быть доступна):

```bash
HUB_ANALYTICS_SMOKE_TEST=1 HUB_ANALYTICS_SMOKE_REPORT=/tmp/report.txt \
  dist/HubAnalytics.app/Contents/MacOS/HubAnalytics
```

- PostgreSQL в сборку не входит — это внешний сервис (Docker Compose или любой
  доступный сервер в `.env`). PyInstaller не кросс-компилирует: `.exe` собирается
  на Windows, `.app` для Intel — на Intel-маке. Подпись ad-hoc (на другом Mac
  Gatekeeper попросит подтверждение). Подробно — [ADR-0005](docs/adr/0005-pyinstaller-packaging.md).

## Структура проекта

```
app/
  config.py                 настройки из .env / окружения
  db/pool.py                потокобезопасный пул psycopg2
  db/schema.sql             схема БД
  db/seed.py                генератор синтетических данных (CLI)
  sql/safety.py             SQL-safety: sqlparse + sqlglot
  sql/formatter.py          проверка параметров и подстановка {{...}} → %(name)s
  sql/template_loader.py    загрузка .sql-шаблонов и packages.json
  sql/templates/            8 SQL-шаблонов и packages.json
  cache/intervals.py        арифметика интервалов дат
  cache/store.py            файловый parquet-кэш с покрытием и блокировками
  loader/incremental.py     fetch_from_db, инкрементальная загрузка, full-режим
  loader/orchestrator.py    параллельный запуск пакета, изоляция ошибок, прогресс
  export/exporters.py       CSV / XLSX / ZIP в памяти
  ui/main.py                st.navigation и страницы
  ui/state.py               общие ресурсы (settings, pool, cache, catalog, hubs)
  ui/views/*.py             «Запросы», «Экспорт», «Кэш»
tests/                      208 тестов (unit + интеграционные + AppTest)
launcher.py                 точка входа PyInstaller
hub_analytics.spec          спецификация сборки
docker-compose.yaml         PostgreSQL 16
docs/adr/                   ADR (8 документов)
docs/analysis.md            сравнение с ТЗ, узкие места, сложности
ai_process.md               как использовался ИИ-агент и как проверялся код
```

## Документация

- [docs/architecture.md](docs/architecture.md) — визуальные схемы: слои, поток
  запроса, логика кэша, конкурентность, упаковка.
- [docs/adr/](docs/adr/) — ADR: навигация Streamlit, пул соединений, SQL-safety,
  инкрементальный кэш, упаковка PyInstaller, конфигурация, модель данных, экспорт.
- [docs/analysis.md](docs/analysis.md) — соответствие ТЗ, узкие места, сложности.
- [ai_process.md](ai_process.md) — процесс работы с ИИ-агентом и контроль качества.
