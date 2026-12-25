-- name: plan_vs_fact
-- description: Выполнение плана по дням: JOIN трёх таблиц (metrics_daily, hub_targets, hubs)
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

WITH fact AS (
    SELECT hub_id, metric_date,
           SUM(order_count) AS orders, SUM(order_sum) AS revenue
    FROM metrics_daily
    WHERE hub_id = ANY({{hub_ids}})
      AND metric_date BETWEEN {{date_from}} AND {{date_to}}
    GROUP BY hub_id, metric_date
),
plan AS (
    SELECT hub_id, target_date AS metric_date,
           SUM(order_count_target) AS orders_plan, SUM(order_sum_target) AS revenue_plan
    FROM hub_targets
    WHERE hub_id = ANY({{hub_ids}})
      AND target_date BETWEEN {{date_from}} AND {{date_to}}
    GROUP BY hub_id, target_date
)
SELECT
    f.hub_id,
    h.hub_code,
    f.metric_date,
    f.orders,
    p.orders_plan,
    f.revenue,
    p.revenue_plan,
    ROUND(100.0 * f.orders / NULLIF(p.orders_plan, 0), 1) AS orders_fulfillment_pct
FROM fact AS f
JOIN hubs AS h ON h.hub_id = f.hub_id
LEFT JOIN plan AS p ON p.hub_id = f.hub_id AND p.metric_date = f.metric_date
ORDER BY f.hub_id, f.metric_date
