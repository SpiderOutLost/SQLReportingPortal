-- name: hub_daily_summary
-- description: Итоги по хабу за день: JOIN с hubs и агрегация GROUP BY
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

SELECT
    m.hub_id,
    h.hub_code,
    h.hub_name,
    h.region,
    m.metric_date,
    SUM(m.order_count)   AS orders,
    SUM(m.order_sum)     AS revenue,
    SUM(m.items_shipped) AS items,
    ROUND(SUM(m.order_sum) / NULLIF(SUM(m.order_count), 0), 2) AS avg_order_value
FROM metrics_daily AS m
JOIN hubs AS h ON h.hub_id = m.hub_id
WHERE m.hub_id = ANY({{hub_ids}})
  AND m.metric_date BETWEEN {{date_from}} AND {{date_to}}
GROUP BY m.hub_id, h.hub_code, h.hub_name, h.region, m.metric_date
ORDER BY m.hub_id, m.metric_date
