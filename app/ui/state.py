"""Общие ресурсы: создаются один раз на процесс и делятся между сессиями."""
import streamlit as st

from app.cache.store import CacheStore
from app.config import load_settings
from app.db.pool import ConnectionPool
from app.loader.incremental import fetch_from_db
from app.sql.template_loader import DEFAULT_TEMPLATES_DIR, load_packages, load_templates

# @st.cache_resource - хранит сам живой объект (ссылку на него) один раз на весь процесс Python
@st.cache_resource
def settings():
    return load_settings()


@st.cache_resource
def pool():
    return ConnectionPool(settings())


@st.cache_resource
def cache():
    # один экземпляр на процесс, иначе блокировки между сессиями не работают
    return CacheStore(settings().cache_dir, fresh_days=settings().fresh_days)


@st.cache_resource
def catalog():
    templates = load_templates(DEFAULT_TEMPLATES_DIR)
    return templates, load_packages(DEFAULT_TEMPLATES_DIR / "packages.json", templates)


@st.cache_data(ttl=600)
def hubs():
    sql = "SELECT hub_id, hub_code, hub_name, region FROM hubs ORDER BY hub_code"
    return fetch_from_db(sql, {}, pool())
