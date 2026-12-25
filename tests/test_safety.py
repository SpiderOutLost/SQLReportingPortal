import pytest

from app.sql.safety import UnsafeQueryError, assert_safe, validate_query

ALLOWED = [
    "SELECT * FROM hubs",
    "SELECT * FROM hubs;",                                   # одна точка с запятой на конце - ок
    "select h.hub_code, count(*) from hubs h join metrics_daily m on m.hub_id = h.hub_id group by 1",
    "SELECT * FROM public.hubs",
    "WITH x AS (SELECT hub_id FROM hubs) SELECT * FROM x",
    "WITH a AS (SELECT 1 AS n), b AS (SELECT n + 1 AS n FROM a) SELECT * FROM b",
    "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 3) SELECT * FROM t",
    "SELECT hub_id FROM hubs UNION ALL SELECT hub_id FROM hub_targets",
    "SELECT hub_id, SUM(order_count) OVER (PARTITION BY hub_id ORDER BY metric_date) FROM metrics_daily",
    "SELECT * FROM hubs WHERE hub_id = ANY(%(hub_ids)s) AND 1 = 1",
    "SELECT * FROM metrics_daily WHERE metric_date BETWEEN %(date_from)s AND %(date_to)s",
    "(SELECT 1)",
    "SELECT * FROM hubs -- комментарий безопасен",
    "SELECT /* блочный */ * FROM hubs",
    "SELECT generate_series(1, 3)",
]

BLOCKED = {
    "drop": "DROP TABLE hubs",
    "drop_mixed_case": "dRoP TaBLe hubs",
    "delete": "DELETE FROM hubs",
    "update": "UPDATE hubs SET region = 'x'",
    "insert": "INSERT INTO hubs (hub_code, hub_name, region) VALUES ('a','b','c')",
    "truncate": "TRUNCATE hubs",
    "create": "CREATE TABLE t (id int)",
    "alter": "ALTER TABLE hubs ADD COLUMN x int",
    "copy": "COPY hubs TO '/tmp/x'",
    "set": "SET ROLE postgres",
    "explain_analyze_delete": "EXPLAIN ANALYZE DELETE FROM hubs",
    "chain": "SELECT 1; DROP TABLE hubs",
    "chain_two_selects": "SELECT 1; SELECT 2",
    "chain_hidden_in_comment_tail": "SELECT 1; /* x */ DELETE FROM hubs; -- y",
    "select_into": "SELECT * INTO backup FROM hubs",
    "for_update": "SELECT * FROM hubs FOR UPDATE",
    "cte_delete": "WITH x AS (DELETE FROM hubs RETURNING *) SELECT * FROM x",
    "cte_insert": "WITH x AS (INSERT INTO hubs (hub_code, hub_name, region) VALUES ('a','b','c') RETURNING *) SELECT * FROM x",
    "nested_cte_delete": "WITH a AS (SELECT 1), b AS (DELETE FROM hubs RETURNING *) SELECT * FROM b",
    "subquery_delete": "SELECT * FROM (WITH x AS (DELETE FROM hubs RETURNING *) SELECT * FROM x) s",
    "pg_sleep": "SELECT pg_sleep(10)",
    "pg_sleep_schema": "SELECT pg_catalog.pg_sleep(10)",
    "pg_sleep_quoted": 'SELECT "pg_sleep"(10)',
    "pg_sleep_upper": "SELECT PG_SLEEP(10)",
    "pg_read_file": "SELECT pg_read_file('/etc/passwd')",
    "table_function": "SELECT * FROM pg_ls_dir('.')",
    "lo_import": "SELECT lo_import('/etc/passwd')",
    "dblink": "SELECT * FROM dblink('host=x', 'select 1') AS t(a int)",
    "set_config": "SELECT set_config('search_path', 'x', false)",
    "nextval": "SELECT nextval('hubs_hub_id_seq')",
    "query_to_xml": "SELECT query_to_xml('delete from hubs', true, true, '')",
    "pg_catalog_table": "SELECT * FROM pg_catalog.pg_user",
    "pg_catalog_join": "SELECT * FROM hubs h JOIN pg_catalog.pg_user u ON true",
    "information_schema": "SELECT * FROM information_schema.tables",
    "system_table_no_schema": "SELECT * FROM pg_shadow",
    "unknown_table": "SELECT * FROM users",
    "other_schema": "SELECT * FROM secret.hubs",
    "catalog_qualified": "SELECT * FROM otherdb.public.hubs",
    # CTE с именем системной таблицы: внутри (без RECURSIVE) имя указывает на НАСТОЯЩУЮ таблицу
    "cte_shadow_self": "WITH pg_shadow AS (SELECT * FROM pg_shadow) SELECT * FROM pg_shadow",
    "cte_shadow_forward": "WITH a AS (SELECT * FROM pg_shadow), pg_shadow AS (SELECT 1) SELECT * FROM a",
    "cte_shadow_in_subquery": "WITH a AS (SELECT 1) SELECT * FROM (SELECT * FROM pg_shadow) s",
    # строка с обратным слэшем: разные парсеры по-разному видят границу строки
    "backslash_quote_trick": "SELECT 'a\\'; DROP TABLE hubs; --'",
    "garbage": "this is not sql at all )(",
    "empty": "",
    "only_spaces": "   \n  ",
    "only_comment": "-- just a comment",
    "only_semicolon": ";",
}


@pytest.mark.parametrize("sql", ALLOWED)
def test_allowed(sql):
    result = validate_query(sql)
    assert result.ok, result.violations
    assert result.clean_sql


@pytest.mark.parametrize("sql", BLOCKED.values(), ids=BLOCKED.keys())
def test_blocked(sql):
    result = validate_query(sql)
    assert not result.ok
    assert result.clean_sql is None
    assert result.violations


def test_clean_sql_has_no_comments_and_no_trailing_semicolon():
    result = validate_query("SELECT 1 /* c */ FROM hubs; -- tail")
    assert result.ok
    assert "/*" not in result.clean_sql and "--" not in result.clean_sql
    assert not result.clean_sql.endswith(";")


def test_assert_safe_returns_clean_sql_and_raises():
    assert assert_safe("SELECT 1 FROM hubs;") == "SELECT 1 FROM hubs"
    with pytest.raises(UnsafeQueryError) as exc:
        assert_safe("DROP TABLE hubs")
    assert exc.value.violations


def test_too_long_query_rejected():
    assert not validate_query("SELECT 1 FROM hubs WHERE " + "1=1 AND " * 5000 + "1=1").ok


def test_all_violations_are_reported():
    result = validate_query("WITH x AS (DELETE FROM hubs RETURNING *) SELECT pg_sleep(1) FROM x")
    text = " ".join(result.violations)
    assert "Delete" in text and "pg_sleep" in text


def test_non_string_input():
    assert not validate_query(None).ok  # type: ignore[arg-type]
