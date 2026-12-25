-- name: running_orders
-- description: Накопительная сумма и скользящее среднее за 7 дней. Зависят от начала периода, поэтому кэшируются целиком
-- cache_mode: full

WITH daily AS (
    SELECT hub_id, metric_date, SUM(order_count) AS orders
    FROM metrics_daily
    WHERE hub_id = ANY({{hub_ids}})
      AND metric_date BETWEEN {{date_from}} AND {{date_to}}
    GROUP BY hub_id, metric_date
)
SELECT
    d.hub_id,
    d.metric_date,
    d.orders,
    SUM(d.orders) OVER (PARTITION BY d.hub_id ORDER BY d.metric_date) AS orders_cumulative,
    ROUND(AVG(d.orders) OVER (
        PARTITION BY d.hub_id ORDER BY d.metric_date
        ROWS BETWEEN 6 PRECEDING AND CURRENT ROW
    ), 2) AS orders_ma7
FROM daily AS d
ORDER BY d.hub_id, d.metric_date
