-- name: daily_totals
-- description: Сырые дневные метрики по хабам и категориям (простая выборка)
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

SELECT
    m.hub_id,
    m.metric_date,
    m.category_id,
    m.order_count,
    m.order_sum,
    m.items_shipped
FROM metrics_daily AS m
WHERE m.hub_id = ANY({{hub_ids}})
  AND m.metric_date BETWEEN {{date_from}} AND {{date_to}}
ORDER BY m.hub_id, m.metric_date, m.category_id
