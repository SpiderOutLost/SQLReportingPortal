from pathlib import Path

import pytest

from app.sql.formatter import build_params, check_template, format_template
from app.sql.safety import validate_query
from app.sql.template_loader import (
    DEFAULT_TEMPLATES_DIR,
    TemplateError,
    load_packages,
    load_templates,
    parse_template,
)
from datetime import date

GOOD = """-- name: demo
-- description: Демо
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

SELECT hub_id, metric_date FROM metrics_daily
WHERE hub_id = ANY({{hub_ids}}) AND metric_date BETWEEN {{date_from}} AND {{date_to}}
"""


def test_parse_ok():
    t = parse_template(GOOD)
    assert (t.name, t.cache_mode, t.date_column, t.hub_column) == ("demo", "incremental", "metric_date", "hub_id")
    assert t.placeholders == {"hub_ids", "date_from", "date_to"}
    assert t.sql.startswith("SELECT")


def test_plain_comments_in_header_are_ignored():
    t = parse_template("-- просто комментарий\n" + GOOD)
    assert t.name == "demo"


@pytest.mark.parametrize("old,new,msg", [
    ("-- name: demo\n", "", "name"),
    ("-- description: Демо\n", "", "description"),
    ("-- cache_mode: incremental", "-- cache_mode: sometimes", "cache_mode"),
    ("-- date_column: metric_date\n", "", "date_column"),
    ("-- hub_column: hub_id\n", "", "hub_column"),
    ("name: demo", "name: Bad-Name", "имя"),
    ("{{date_to}}", "{{evil}}", "неизвестные"),
    ("AND metric_date BETWEEN {{date_from}} AND {{date_to}}", "", "не хватает"),
])
def test_parse_errors(old, new, msg):
    with pytest.raises(TemplateError, match=msg):
        parse_template(GOOD.replace(old, new))


def test_duplicate_key():
    with pytest.raises(TemplateError, match="дважды"):
        parse_template("-- name: a\n" + GOOD)


def test_empty_body():
    with pytest.raises(TemplateError, match="пустое"):
        parse_template("-- name: a\n-- description: d\n-- cache_mode: full\n")


def test_full_mode_needs_no_columns():
    t = parse_template("-- name: a\n-- description: d\n-- cache_mode: full\nSELECT 1 FROM hubs")
    assert t.date_column is None


def test_placeholder_in_comment_is_ignored():
    t = parse_template(
        "-- name: a\n-- description: d\n-- cache_mode: full\n"
        "SELECT 1 FROM hubs -- {{evil}}\n"
    )
    assert t.placeholders == frozenset()


def test_file_name_must_match(tmp_path: Path):
    (tmp_path / "other.sql").write_text(GOOD, encoding="utf-8")
    with pytest.raises(TemplateError, match="не совпадает"):
        load_templates(tmp_path)


def test_empty_dir(tmp_path: Path):
    with pytest.raises(TemplateError):
        load_templates(tmp_path)


# ---- шаблоны проекта ------------------------------------------------------
@pytest.fixture(scope="module")
def templates():
    return load_templates(DEFAULT_TEMPLATES_DIR)


def test_at_least_six_templates_both_modes(templates):
    assert len(templates) >= 6
    assert {t.cache_mode for t in templates.values()} == {"incremental", "full"}


def test_required_sql_features_are_covered(templates):
    body = " ".join(t.sql.upper() for t in templates.values())
    for feature in ("WITH ", "UNION ALL", "JOIN ", "GROUP BY", " OVER (", "WITH RECURSIVE"):
        assert feature in body, feature


def test_every_template_passes_safety(templates):
    for name, t in templates.items():
        assert check_template(t) == (), name


def test_formatted_templates_are_safe_for_real_params(templates):
    params = build_params([1, 2, 3], date(2024, 1, 1), date(2024, 3, 31))
    for t in templates.values():
        sql, _ = format_template(t, params)
        assert validate_query(sql).ok, t.name


def test_window_templates_are_full_mode(templates):
    # оконные функции зависят от границ периода: частичная догрузка дала бы неверные значения
    for t in templates.values():
        if " OVER (" in t.sql.upper():
            assert t.cache_mode == "full", t.name


def test_packages_load(templates):
    packages = load_packages(DEFAULT_TEMPLATES_DIR / "packages.json", templates)
    assert {"base", "all"} <= packages.keys()
    assert set(packages["all"].templates) == set(templates)


def test_package_with_unknown_template(tmp_path, templates):
    p = tmp_path / "p.json"
    p.write_text('{"packages":[{"name":"x","templates":["nope"]}]}', encoding="utf-8")
    with pytest.raises(TemplateError, match="нет шаблонов"):
        load_packages(p, templates)
