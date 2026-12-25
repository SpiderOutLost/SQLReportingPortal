import streamlit as st

from app.export.exporters import to_csv_bytes, to_excel_bytes, to_zip_bytes

st.title("Экспорт")
result = st.session_state.get("result")
if not result or not result.results:
    st.info("Сначала выполните запросы.")
    st.stop()

chosen = st.multiselect("Таблицы", list(result.results), default=list(result.results))
fmt = st.radio("Формат", ["ZIP (CSV)", "Excel", "CSV (одна таблица)"], horizontal=True)

if not chosen:
    st.warning("Выберите хотя бы одну таблицу.")
elif fmt.startswith("CSV") and len(chosen) != 1:
    st.warning("Для CSV выберите ровно одну таблицу.")
elif st.button("Подготовить файл"):  # файл строится только по запросу
    tables = {n: result.results[n] for n in chosen}
    try:
        if fmt == "Excel":
            data, name = to_excel_bytes(tables), "report.xlsx"
        elif fmt.startswith("ZIP"):
            data, name = to_zip_bytes(tables), "report.zip"
        else:
            data, name = to_csv_bytes(tables[chosen[0]]), f"{chosen[0]}.csv"
        st.download_button("Скачать", data, file_name=name)
    except ValueError as exc:
        st.error(str(exc))
