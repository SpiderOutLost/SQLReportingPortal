-- name: category_tree_totals
-- description: Итоги по корневым категориям: рекурсивный CTE обходит дерево категорий
-- cache_mode: incremental
-- date_column: metric_date
-- hub_column: hub_id

WITH RECURSIVE tree AS (
    SELECT category_id, category_id AS root_id, category_name AS root_name
    FROM categories
    WHERE parent_category_id IS NULL
    UNION ALL
    SELECT c.category_id, t.root_id, t.root_name
    FROM categories AS c
    JOIN tree AS t ON c.parent_category_id = t.category_id
)
SELECT
    m.hub_id,
    m.metric_date,
    t.root_id   AS root_category_id,
    t.root_name AS root_category,
    SUM(m.order_count) AS orders,
    SUM(m.order_sum)   AS revenue
FROM metrics_daily AS m
JOIN tree AS t ON t.category_id = m.category_id
WHERE m.hub_id = ANY({{hub_ids}})
  AND m.metric_date BETWEEN {{date_from}} AND {{date_to}}
GROUP BY m.hub_id, m.metric_date, t.root_id, t.root_name
ORDER BY m.hub_id, m.metric_date, t.root_id
