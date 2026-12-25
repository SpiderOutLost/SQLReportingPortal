-- name: category_daily
-- description: Метрики по категориям за день: CTE + JOIN с categories
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

WITH filtered AS (
    SELECT hub_id, metric_date, category_id, order_count, order_sum, items_shipped
    FROM metrics_daily
    WHERE hub_id = ANY({{hub_ids}})
      AND metric_date BETWEEN {{date_from}} AND {{date_to}}
)
SELECT
    f.hub_id,
    f.metric_date,
    f.category_id,
    c.category_name,
    SUM(f.order_count) AS orders,
    SUM(f.order_sum)   AS revenue,
    ROUND(SUM(f.items_shipped)::numeric / NULLIF(SUM(f.order_count), 0), 2) AS items_per_order
FROM filtered AS f
JOIN categories AS c ON c.category_id = f.category_id
GROUP BY f.hub_id, f.metric_date, f.category_id, c.category_name
ORDER BY f.hub_id, f.metric_date, f.category_id
