-- name: plan_fact_union
-- description: Факт и план одной таблицей: UNION ALL внутри CTE
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

WITH combined AS (
    SELECT m.hub_id, m.metric_date AS dt, 'fact' AS kind,
           m.order_count AS orders, m.order_sum AS revenue
    FROM metrics_daily AS m
    WHERE m.hub_id = ANY({{hub_ids}})
      AND m.metric_date BETWEEN {{date_from}} AND {{date_to}}
    UNION ALL
    SELECT t.hub_id, t.target_date AS dt, 'plan' AS kind,
           t.order_count_target AS orders, t.order_sum_target AS revenue
    FROM hub_targets AS t
    WHERE t.hub_id = ANY({{hub_ids}})
      AND t.target_date BETWEEN {{date_from}} AND {{date_to}}
)
SELECT
    c.hub_id,
    h.hub_code,
    c.dt AS metric_date,
    c.kind,
    SUM(c.orders)  AS orders,
    SUM(c.revenue) AS revenue
FROM combined AS c
JOIN hubs AS h ON h.hub_id = c.hub_id
GROUP BY c.hub_id, h.hub_code, c.dt, c.kind
ORDER BY c.hub_id, c.dt, c.kind
