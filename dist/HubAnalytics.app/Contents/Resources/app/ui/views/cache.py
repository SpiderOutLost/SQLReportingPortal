import streamlit as st

from app.ui import state

st.title("Кэш")
store = state.cache()
entries = store.list_entries()
if not entries:
    st.info("Кэш пуст.")
    st.stop()

st.metric("Размер, МБ", f"{sum(e['size_bytes'] for e in entries) / 1e6:.2f}")
st.dataframe(entries, hide_index=True)

name = st.selectbox("Шаблон", sorted({e["template"] for e in entries}))
if st.button("Очистить шаблон"):
    store.invalidate(name)
    st.rerun()
if st.checkbox("Подтверждаю полную очистку") and st.button("Очистить всё"):
    store.clear()
    st.rerun()
