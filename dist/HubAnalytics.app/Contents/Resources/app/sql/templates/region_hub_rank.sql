-- name: region_hub_rank
-- description: Рейтинг хабов внутри региона за период (RANK, доля региона). Ранг считается только среди выбранных хабов
-- cache_mode: full

WITH hub_totals AS (
    SELECT m.hub_id,
           SUM(m.order_count) AS orders,
           SUM(m.order_sum)   AS revenue
    FROM metrics_daily AS m
    WHERE m.hub_id = ANY({{hub_ids}})
      AND m.metric_date BETWEEN {{date_from}} AND {{date_to}}
    GROUP BY m.hub_id
)
SELECT
    h.region,
    h.hub_code,
    h.hub_name,
    t.orders,
    t.revenue,
    RANK() OVER (PARTITION BY h.region ORDER BY t.orders DESC) AS rank_in_region,
    ROUND(100.0 * t.orders / SUM(t.orders) OVER (PARTITION BY h.region), 1) AS share_in_region_pct
FROM hub_totals AS t
JOIN hubs AS h ON h.hub_id = t.hub_id
ORDER BY h.region, rank_in_region, h.hub_code
