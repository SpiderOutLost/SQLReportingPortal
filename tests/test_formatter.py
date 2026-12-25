from datetime import date, datetime

import pytest

from app.sql.formatter import build_params, check_template, format_template
from app.sql.template_loader import QueryTemplate, TemplateError

D1, D2 = date(2024, 1, 1), date(2024, 1, 10)


def _tpl(sql, mode="full", **kw):
    return QueryTemplate(name="t", description="d", cache_mode=mode, sql=sql, **kw)


# ---- build_params ---------------------------------------------------------
def test_build_params_ok_dedupes_and_sorts():
    p = build_params([3, 1, 3, 2], D1, D2)
    assert p == {"hub_ids": [1, 2, 3], "date_from": D1, "date_to": D2}


def test_single_day_is_allowed():
    assert build_params([1], D1, D1)["date_from"] == D1


def test_reversed_dates():
    with pytest.raises(ValueError, match="позже"):
        build_params([1], D2, D1)


def test_empty_hubs():
    with pytest.raises(ValueError, match="хаб"):
        build_params([], D1, D2)


@pytest.mark.parametrize("bad", [["1"], [1.5], [None], [True], ["1; DROP TABLE hubs"]])
def test_hub_ids_must_be_int(bad):
    with pytest.raises(ValueError):
        build_params(bad, D1, D2)


def test_range_limit_is_inclusive():
    assert build_params([1], date(2024, 1, 1), date(2024, 1, 10), max_days=10)
    with pytest.raises(ValueError, match="лимит"):
        build_params([1], date(2024, 1, 1), date(2024, 1, 11), max_days=10)


def test_dates_must_be_dates():
    with pytest.raises(ValueError):
        build_params([1], "2024-01-01", D2)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        build_params([1], datetime(2024, 1, 1), D2)  # type: ignore[arg-type]


# ---- format_template ------------------------------------------------------
def test_placeholders_become_bind_params():
    t = _tpl("SELECT 1 FROM metrics_daily WHERE hub_id = ANY({{hub_ids}}) AND metric_date >= {{ date_from }}")
    sql, params = format_template(t, build_params([2, 1], D1, D2))
    assert sql.endswith("= ANY(%(hub_ids)s) AND metric_date >= %(date_from)s")
    assert params == {"hub_ids": [1, 2], "date_from": D1}  # date_to не используется


def test_user_values_never_inlined():
    t = _tpl("SELECT 1 FROM hubs WHERE hub_id = ANY({{hub_ids}})")
    sql, params = format_template(t, build_params([7], D1, D2))
    assert "7" not in sql and params["hub_ids"] == [7]


def test_unknown_placeholder():
    with pytest.raises(TemplateError, match="неизвестный"):
        format_template(_tpl("SELECT {{evil}}"), build_params([1], D1, D2))


def test_missing_param():
    with pytest.raises(TemplateError, match="не переданы"):
        format_template(_tpl("SELECT {{date_from}}"), {})


def test_percent_signs_are_escaped():
    t = _tpl("SELECT * FROM hubs WHERE hub_name LIKE 'a%' AND hub_id = ANY({{hub_ids}})")
    sql, params = format_template(t, build_params([1], D1, D2))
    assert "'a%%'" in sql and "%(hub_ids)s" in sql
    assert params == {"hub_ids": [1]}


# ---- check_template -------------------------------------------------------
def test_check_template_ok_and_bad():
    assert check_template(_tpl("SELECT * FROM hubs WHERE hub_id = ANY({{hub_ids}})")) == ()
    assert check_template(_tpl("DELETE FROM hubs WHERE hub_id = ANY({{hub_ids}})"))
