from app.config import Settings, load_settings


def _settings(**kw):
    base = dict(db_host="localhost", db_port=5432, db_name="db", db_user="u", db_password="p")
    base.update(kw)
    return Settings(**base)


def test_defaults():
    s = _settings()
    assert s.fresh_days == 1
    assert s.connect_timeout_s == 5
    assert s.max_rows > 0
    assert s.statement_timeout_ms > 0
    assert s.max_date_range_days > 0


def test_connect_kwargs_include_timeout_and_search_path():
    kw = _settings().connect_kwargs()
    assert kw["connect_timeout"] == 5
    assert "search_path=pg_catalog,public" in kw["options"]
    assert "statement_timeout=30000" in kw["options"]


def test_load_settings_reads_new_env(monkeypatch):
    monkeypatch.setenv("DB_NAME", "db")
    monkeypatch.setenv("DB_USER", "u")
    monkeypatch.setenv("DB_PASSWORD", "p")
    monkeypatch.setenv("FRESH_DAYS", "2")
    monkeypatch.setenv("MAX_ROWS", "123")
    monkeypatch.setenv("CONNECT_TIMEOUT_S", "7")
    s = load_settings()
    assert s.fresh_days == 2 and s.max_rows == 123 and s.connect_timeout_s == 7


def test_load_settings_rejects_invalid_values(monkeypatch):
    monkeypatch.setenv("DB_NAME", "db")
    monkeypatch.setenv("DB_USER", "u")
    monkeypatch.setenv("DB_PASSWORD", "p")
    monkeypatch.setenv("FRESH_DAYS", "-1")
    try:
        load_settings()
    except ValueError as exc:
        assert "FRESH_DAYS" in str(exc)
    else:
        raise AssertionError("ожидалась ValueError")
