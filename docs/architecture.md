# Архитектура проекта

Визуальное описание: слои, поток запроса, логика кэша, упаковка.

## 1. Слои и зависимости

```mermaid
flowchart TB
    subgraph UI["Браузер — Streamlit UI (app/ui)"]
        MAIN["main.py<br/>st.navigation"]
        Q["views/queries.py"]
        E["views/export.py"]
        CS["views/cache.py"]
        MAIN --> Q
        MAIN --> E
        MAIN --> CS
    end

    subgraph SHARED["Общие ресурсы процесса (state.py)"]
        SET["settings<br/>st.cache_resource"]
        POOLR["pool<br/>st.cache_resource"]
        CACHER["cache<br/>st.cache_resource"]
        CAT["catalog<br/>st.cache_resource"]
        HUBS["hubs<br/>st.cache_data ttl=600"]
    end

    subgraph CORE["Ядро загрузки"]
        ORCH["loader/orchestrator.py<br/>run_package — ThreadPoolExecutor"]
        LOAD["loader/incremental.py<br/>load_template, fetch_from_db"]
        INT["cache/intervals.py<br/>merge / subtract / intersect"]
        FMT["sql/formatter.py<br/>build_params, format_template"]
        TL["sql/template_loader.py<br/>.sql + packages.json"]
    end

    subgraph INFRA["Инфраструктура"]
        SAFE["sql/safety.py<br/>sqlparse + sqlglot AST"]
        STORE["cache/store.py<br/>parquet + JSON, RLock-полосы"]
        POOL["db/pool.py<br/>ConnectionPool + семафор"]
        EXP["export/exporters.py<br/>CSV / XLSX / ZIP"]
    end

    DB[("PostgreSQL 16<br/>Docker :5432")]
    DISK[("CACHE_DIR<br/>файлы кэша")]

    Q --> SET & POOLR & CACHER & CAT & HUBS
    E --> EXP
    CS --> STORE
    Q --> ORCH
    ORCH --> LOAD
    LOAD --> INT
    LOAD --> FMT
    LOAD --> STORE
    LOAD --> SAFE
    LOAD --> POOL
    FMT --> TL
    FMT --> SAFE
    SAFE --> POOL
    POOL --> DB
    STORE --> DISK
    CAT --> TL
    HUBS --> LOAD
```

Правила зависимостей:

- `cache/intervals.py` — чистый Python без БД, диска и Streamlit (легко тестировать).
- `sql/safety.py` знает только `sqlparse`/`sqlglot`; про пул и кэш — ничего.
- `db/pool.py` не умеет выполнять SQL пользователя: он только выдаёт соединение.
- `ui/*` не работает с `psycopg2` и файлами кэша напрямую — только через `state.py`
  и функции ядра.

## 2. Поток запроса (первый запрос)

```mermaid
sequenceDiagram
    actor A as Аналитик
    participant UI as queries.py
    participant SS as session_state
    participant O as run_package
    participant L as load_template
    participant C as CacheStore
    participant F as fetch_from_db
    participant S as safety
    participant P as ConnectionPool
    participant DB as PostgreSQL

    A->>UI: «Выполнить» (шаблоны, хабы 1,2, 22..31 дек)
    UI->>O: run_package(...)
    O->>L: load_template(template, hubs, period)
    L->>L: build_params — проверка типов, дат, лимита
    L->>C: locked(hub_1, hub_2)
    L->>C: coverage(hub) → []
    L->>L: gaps = subtract([22..31], []) = [22..31]
    L->>L: format_template → %(hub_ids)s, %(date_from)s...
    L->>F: fetch(sql, params)
    F->>S: assert_safe(sql)
    S-->>F: clean_sql
    F->>P: connection()
    P->>DB: SET TRANSACTION READ ONLY
    P->>DB: execute(clean_sql, params)
    DB-->>P: строки
    P-->>F: DataFrame (rollback, возврат в пул)
    F-->>L: df
    L->>C: append(hub 1 и hub 2) → parquet + JSON
    L-->>O: LoadResult (1 запрос к БД)
    O-->>UI: PackageResult
    UI->>SS: result = PackageResult
    UI-->>A: метрики + вкладки таблиц
```

Повторный запрос того же периода: `coverage` уже `[22..31]` → `subtract` даёт `[]`
→ `fetch_from_db` не вызывается → **0 запросов к БД**, чтение из parquet.

```mermaid
sequenceDiagram
    participant L as load_template
    participant C as CacheStore
    participant F as fetch_from_db
    Note over L,F: Повторный запрос 22..31
    L->>C: coverage → [22..31]
    L->>C: read(22..31) → DataFrame
    L-->>L: db_queries = 0
    Note over L,F: Расширение до 5 января
    L->>C: coverage → [22..31]
    L->>L: gaps = subtract([22..05], [22..31]) = [01..05]
    L->>F: один запрос только за 01..05
    F-->>L: df
    L->>C: append(01..05)
    L->>C: read(22..31)
    L-->>L: concat + stable sort
```

## 3. Логика `load_template`

```mermaid
flowchart TD
    A["load_template"] --> B["build_params:<br/>типы, from<=to, ≤ MAX_DATE_RANGE_DAYS, хабы"]
    B --> C{"cache_mode?"}

    C -->|incremental| D["locked(все хабы)"]
    D --> E["coverage для каждого хаба"]
    E --> F["gaps = subtract(requested, coverage)"]
    F --> G{"есть дыры?"}
    G -->|да| H["группировка хабов по одинаковой дыре"]
    H --> I["format_template + fetch_from_db<br/>один запрос на группу"]
    I --> J["фильтр по хабу и дыре"]
    J --> K["cache.append: замена строк + покрытие"]
    K --> L["read(covered части)"]
    G -->|нет| L
    L --> M{"битый parquet?"}
    M -->|да| N["удалить запись, fetch_gaps заново"]
    N --> O["concat(кэш, догруженное) + stable sort"]
    M -->|нет| O

    C -->|full| P{"get_full(шаблон, хабы, период)?"}
    P -->|есть| O
    P -->|нет| Q["lock full-ключа → повторная проверка"]
    Q --> R["fetch_from_db → put_full, если end ≤ horizon"]
    R --> O
```

## 4. Кэш на диске

```text
CACHE_DIR/
├── hub_daily_summary/                 incremental
│   ├── hub_1.parquet                  строки хаб 1
│   ├── hub_1.json                     covered, sql_hash, columns
│   ├── hub_2.parquet
│   └── hub_2.json
├── running_orders/                    full (оконные функции)
│   └── full_<sha256[:20]>.parquet     ключ = hash(sql_hash|хабы|start|end)
└── ...
```

```text
Запрос 22..31:   [DB 22..31]                    → covered [22..31]
Повтор 22..31:   [кэш 22..31]                   → 0 запросов к БД
Запрос 25..05:   [кэш 25..31][DB 01..05]        → covered [22..31] + [01..05] → merge [22..05]
```

Запись `append`: временный `.tmp` → `os.replace` (parquet), затем временный `.tmp` →
`os.replace` (JSON). Сначала данные, потом покрытие.

## 5. Конкурентность

```mermaid
flowchart LR
    subgraph ST["Потоки сессий Streamlit"]
        S1["Сессия 1<br/>скрипт queries.py"]
        S2["Сессия 2<br/>скрипт queries.py"]
    end

    subgraph WK["Пул run_package (≤ POOL_MAX)"]
        W1["worker: шаблон A"]
        W2["worker: шаблон B"]
        W3["worker: шаблон C"]
    end

    S1 --> WK
    S2 --> WK
    S1 --> STORE
    S2 --> STORE
    W1 --> STORE
    W2 --> STORE
    W3 --> STORE

    STORE[("CacheStore<br/>64 RLock-полосы + _tree_lock")]
    W1 --> POOL[("ConnectionPool<br/>ThreadedConnectionPool + BoundedSemaphore")]
    W2 --> POOL
    W3 --> POOL
    POOL --> PG[("PostgreSQL")]
```

- Блокировки кэша берутся по ключам `шаблон:хаб` (или `шаблон:full:...`) в
  отсортированном порядке полос — deadlock невозможен.
- Блокировка держится на время запроса к БД → single-flight: второй поток с тем же
  запросом ждёт и читает готовое из кэша.

## 6. Упаковка PyInstaller

```text
dist/HubAnalytics.app/
└── Contents/
    ├── MacOS/HubAnalytics               bootloader → launcher.py
    ├── Frameworks/                      sys._MEIPASS
    │   ├── python + библиотеки
    │   ├── streamlit/static/            фронтенд Streamlit
    │   ├── sqlglot/dialects/            диалекты (collect_all)
    │   ├── pyarrow/                     parquet-движок
    │   ├── app/ui/*.py                  страницы читаются с диска
    │   ├── app/sql/templates/           *.sql + packages.json
    │   └── .env                         встроенный (копируется при 1-м запуске)
    └── Resources/.env                   fallback

~/Library/Application Support/HubAnalytics/    (записываемые данные)
├── .env                                     пользовательский, можно править
├── cache/                                   parquet + JSON
└── launcher.log                             traceback при console=False
```

## 7. ASCII-версия слоёв (для печати)

```text
┌──────────────────────────── Браузер: Streamlit UI ────────────────────────────┐
│ main.py (st.navigation) → queries.py │ export.py │ cache.py                    │
│        │                     │                ▲                  │             │
│        │                     ▼                │ session_state    ▼             │
│        │             state.py: settings, pool, cache, catalog   CacheStore    │
└────────┼─────────────────────┼──────────────────────────────────┼─────────────┘
         ▼                     │                                  │
 orchestrator.run_package      │                                  │
 (ThreadPoolExecutor ≤ POOL_MAX)                                  │
         ▼                     │                                  │
 loader.incremental.load_template ──────────────► cache/store.py ─┴─► CACHE_DIR
         │            │               (parquet + JSON)               (диск)
         ▼            ▼
 intervals.py    sql/formatter.py ──► template_loader.py (.sql, packages.json)
 (subtract…)     (build_params, format_template)
                       │
                       ▼
                 fetch_from_db ──► sql/safety.py (sqlparse + sqlglot)
                       │
                       ▼
                 db/pool.py (ConnectionPool, семафор, проверка живости)
                       │
                       ▼
                 PostgreSQL 16 (Docker :5432)
```
