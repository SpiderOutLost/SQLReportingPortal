from datetime import date, timedelta

import streamlit as st

from app.loader.orchestrator import run_package
from app.sql.template_loader import QueryPackage
from app.ui import state

st.title("Запросы")
try:
    hubs, cfg = state.hubs(), state.settings()
    templates, packages = state.catalog()
    store = state.cache()
except Exception as exc:
    st.error(f"Не удалось запустить приложение. Проверьте .env и базу. {exc}")
    st.stop()

package = packages[st.selectbox("Пакет", list(packages), format_func=lambda n: packages[n].description)]
names = st.multiselect("Запросы", list(templates), default=list(package.templates),
                       key=f"q_{package.name}", help="Набор из пакета можно изменить")

regions = st.multiselect("Регионы", sorted(hubs["region"].unique()))
visible = hubs[hubs["region"].isin(regions)] if regions else hubs
labels = {int(r.hub_id): f"{r.hub_name} ({r.hub_code})" for r in visible.itertuples()}
if st.checkbox("Все хабы из списка"):
    selected = list(labels)
else:
    selected = st.multiselect("Хабы", list(labels), format_func=labels.get)

# Конец периода по умолчанию не заходит в свежие дни — иначе такие данные
# не кэшируются и каждый повторный запуск снова идёт в БД.
yesterday = date.today() - timedelta(days=1)
default_end = min(yesterday, store.horizon)
period = st.date_input("Период", (default_end - timedelta(days=29), default_end))

if st.button("Выполнить", type="primary"):
    if not names or not selected or len(period) != 2:
        st.warning("Выберите запросы, хабы и обе даты.")
    else:
        bar = st.progress(0.0)
        try:
            st.session_state["result"] = run_package(
                QueryPackage("custom", "", tuple(names)), templates, selected, *period,
                cache=store, pool=state.pool(),
                max_workers=cfg.pool_max, max_days=cfg.max_date_range_days,
                max_rows=cfg.max_rows,
                progress_cb=lambda n, done, total: bar.progress(done / total, text=n),
            )
            st.session_state["result_meta"] = (
                f"Хабы: {len(selected)}, период: {period[0]}..{period[1]}"
            )
        except Exception as exc:
            st.session_state.pop("result", None)
            st.session_state.pop("result_meta", None)
            st.error(str(exc))
        bar.empty()

result = st.session_state.get("result")
if result:
    st.caption("Последний выполненный запуск" + (
        f" — {st.session_state['result_meta']}" if "result_meta" in st.session_state else ""
    ))
    a, b, c, d = st.columns(4)
    a.metric("Запросов к БД", result.total_db_queries)
    b.metric("Строк из кэша", result.total_from_cache_rows)
    c.metric("Строк из БД", result.total_from_db_rows)
    d.metric("Время, с", f"{result.elapsed_s:.2f}")
    for name, message in result.errors.items():
        st.error(f"{name}: {message}")
    if result.results:
        for tab, (name, df) in zip(st.tabs(list(result.results)), result.results.items()):
            tab.caption(templates[name].description)
            tab.dataframe(df, hide_index=True)
