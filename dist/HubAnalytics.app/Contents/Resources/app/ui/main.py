"""Запуск из корня проекта: streamlit run app/ui/main.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

st.set_page_config(page_title="Аналитика хабов", layout="wide")
st.navigation([
    st.Page("views/queries.py", title="Запросы", default=True),
    st.Page("views/export.py", title="Экспорт"),
    st.Page("views/cache.py", title="Кэш"),
]).run()
