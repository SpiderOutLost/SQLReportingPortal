"""SQL-safety: пропускаем только один безопасный SELECT.

Защита живёт в коде приложения, а не в БД. Схема проверки:
  1. sqlparse: убираем комментарии и считаем инструкции (первый "сплиттер");
  2. sqlglot: строим AST диалекта Postgres и снова считаем инструкции
     (второй, независимый "сплиттер"): обе библиотеки должны согласиться;
  3. по AST проверяем корень, запрещённые узлы, функции и таблицы.

Выполнять нужно ТОЛЬКО ValidationResult.clean_sql: тот самый текст, который
проверили (без комментариев), а не исходную строку.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import sqlglot
import sqlparse
from sqlglot import exp
from sqlglot.errors import SqlglotError

MAX_QUERY_LENGTH = 20_000

# Таблицы, которые можно читать (allowlist). Всё остальное, включая pg_catalog
# и information_schema, запрещено.
ALLOWED_TABLES = frozenset(
    {"hubs", "hubs_external_ids", "categories", "metrics_daily", "hub_targets"}
)
ALLOWED_SCHEMAS = frozenset({"public"})

# Узлы AST, которых не должно быть нигде в запросе (в том числе внутри CTE).
_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterTable",
    "TruncateTable", "Command", "Copy", "Into", "Lock", "Set", "Use", "Grant",
    "Revoke", "Transaction", "Commit", "Rollback", "Analyze", "Declare", "Pragma",
)
_REQUIRED_NODE_NAMES = ("Insert", "Update", "Delete", "Drop", "Create", "Command", "Copy", "Into", "Lock")

# Опасные функции (denylist). Дополняет allowlist таблиц, но не заменяет его.
DENIED_FUNCTIONS = frozenset({
    "set_config", "current_setting", "nextval", "currval", "setval", "lastval",
    "query_to_xml", "query_to_xml_and_xmlschema", "table_to_xml", "schema_to_xml",
    "database_to_xml", "cursor_to_xml", "inet_server_addr", "inet_server_port",
    "inet_client_addr", "inet_client_port",
})
DENIED_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink", "txid_")


def _resolve_forbidden() -> tuple[type, ...]:
    classes = tuple(getattr(exp, n) for n in _FORBIDDEN_NODE_NAMES if hasattr(exp, n))
    # Если версия sqlglot переименовала ключевые узлы, лучше упасть сразу,
    # чем молча перестать блокировать DROP или DELETE.
    missing = [n for n in _REQUIRED_NODE_NAMES if not hasattr(exp, n)]
    if missing:
        raise ImportError(f"Эта версия sqlglot не содержит узлов {missing}; обновите safety.py")
    return classes


FORBIDDEN_NODES = _resolve_forbidden()


class UnsafeQueryError(Exception):
    def __init__(self, violations: tuple[str, ...]):
        self.violations = violations
        super().__init__("; ".join(violations))


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    violations: tuple[str, ...]
    clean_sql: Optional[str] = None  # выполнять нужно именно его


# ------------------------------------------------------------------ шаги ---
def _split_statements(sql: str) -> list[str]:
    return [s.strip().rstrip(";").strip() for s in sqlparse.split(sql) if s.strip().strip(";").strip()]


def _check_root(ast: exp.Expression) -> list[str]:
    if not isinstance(ast, exp.Query):
        return [f"Разрешён только SELECT, получено: {type(ast).__name__}"]
    return []


def _check_forbidden_nodes(ast: exp.Expression) -> list[str]:
    found: dict[str, None] = {}
    for node in ast.walk():
        if isinstance(node, FORBIDDEN_NODES):
            found[f"Запрещённая конструкция: {type(node).__name__}"] = None
    return list(found)


def _check_functions(ast: exp.Expression) -> list[str]:
    found: dict[str, None] = {}
    for node in ast.find_all(exp.Func):
        name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
        if name in DENIED_FUNCTIONS or name.startswith(DENIED_FUNCTION_PREFIXES):
            found[f"Запрещённая функция: {name}"] = None
    return list(found)


def _cte_name(cte: exp.CTE) -> str:
    return cte.alias.lower()


def _visible_ctes(table: exp.Table) -> set[str]:
    """Имена CTE, на которые этот Table МОЖЕТ ссылаться по правилам SQL.

    Это важно: `WITH pg_shadow AS (SELECT * FROM pg_shadow) ...` - внутри
    определения CTE имя pg_shadow (без RECURSIVE) указывает на НАСТОЯЩУЮ
    таблицу. Если считать любое имя CTE разрешённым, так можно прочитать
    системный каталог. Поэтому учитываем область видимости.
    """
    visible: set[str] = set()
    child: exp.Expression = table
    parent = table.parent
    while parent is not None:
        if isinstance(parent, exp.With):
            recursive = bool(parent.args.get("recursive"))
            for cte in parent.expressions:
                if cte is child:
                    if recursive:
                        visible.add(_cte_name(cte))
                    break
                visible.add(_cte_name(cte))  # ранее объявленные CTE
        elif isinstance(parent, exp.Query):
            with_ = parent.args.get("with_")
            if with_ is not None and child is not with_:  # мы в теле запроса, не в WITH
                visible.update(_cte_name(c) for c in with_.expressions)
        child, parent = parent, parent.parent
    return visible


def _check_tables(ast: exp.Expression) -> list[str]:
    found: dict[str, None] = {}
    for table in ast.find_all(exp.Table):
        ident = table.this
        if not isinstance(ident, exp.Identifier):
            continue  # табличная функция: проверяется в _check_functions
        name = ident.name if ident.quoted else ident.name.lower()
        schema, catalog = table.db, table.catalog
        if catalog:
            found[f"Запрещено обращение к каталогу: {catalog}"] = None
            continue
        if schema:
            if schema.lower() not in ALLOWED_SCHEMAS:
                found[f"Запрещена схема: {schema}"] = None
                continue
        elif name.lower() in _visible_ctes(table):
            continue  # честная ссылка на CTE
        if name not in ALLOWED_TABLES:
            found[f"Таблица не разрешена: {name}"] = None
    return list(found)


# ------------------------------------------------------------------ API ----
def validate_query(sql: str) -> ValidationResult:
    if not isinstance(sql, str) or not sql.strip():
        return ValidationResult(False, ("Пустой запрос",))
    if len(sql) > MAX_QUERY_LENGTH:
        return ValidationResult(False, (f"Запрос длиннее {MAX_QUERY_LENGTH} символов",))

    # 1. Комментарии убираем сами и дальше работаем только с очищенным текстом.
    cleaned = sqlparse.format(sql, strip_comments=True)

    # 2. Первый сплиттер: sqlparse
    statements = _split_statements(cleaned)
    if not statements:
        return ValidationResult(False, ("Пустой запрос",))
    if len(statements) > 1:
        return ValidationResult(False, ("Допустима только одна инструкция",))
    clean_sql = statements[0]

    # 3. Второй сплиттер и AST: sqlglot
    try:
        parsed = [s for s in sqlglot.parse(clean_sql, dialect="postgres") if s is not None]
    except SqlglotError as e:
        return ValidationResult(False, (f"Не удалось разобрать запрос: {str(e)[:120]}",))
    if len(parsed) != 1:
        return ValidationResult(False, ("Допустима только одна инструкция",))
    ast = parsed[0]

    # 4. Проверки по AST (копим все нарушения, чтобы показать их пользователю)
    violations = (
        _check_root(ast)
        + _check_forbidden_nodes(ast)
        + _check_functions(ast)
        + _check_tables(ast)
    )
    if violations:
        return ValidationResult(False, tuple(violations))
    return ValidationResult(True, (), clean_sql)


def assert_safe(sql: str) -> str:
    """Возвращает clean_sql или бросает UnsafeQueryError."""
    result = validate_query(sql)
    if not result.ok:
        raise UnsafeQueryError(result.violations)
    assert result.clean_sql is not None
    return result.clean_sql
