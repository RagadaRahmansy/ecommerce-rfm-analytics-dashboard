-- Model: silver.stg_order_items
-- Deduplicated order items enriched with product COGS and line-level margin
WITH dedup_items AS (
    SELECT
        oi.order_item_id,
        oi.order_id,
        oi.product_id,
        CAST(oi.quantity AS BIGINT) AS quantity,
        CAST(oi.unit_price AS DOUBLE) AS unit_price_usd,
        CAST(oi.updated_at AS TIMESTAMPTZ) AS updated_ts,
        ROW_NUMBER() OVER (
            PARTITION BY oi.order_item_id
            ORDER BY CAST(oi.updated_at AS TIMESTAMPTZ) DESC, oi._ingested_at DESC
        ) AS rn
    FROM bronze.order_items AS oi
    WHERE oi.order_item_id IS NOT NULL
)
SELECT
    i.order_item_id,
    i.order_id,
    i.product_id,
    p.category,
    i.quantity,
    i.unit_price_usd,
    COALESCE(p.unit_cost_usd, 0.0) AS unit_cost_usd,
    ROUND(i.quantity * i.unit_price_usd, 2) AS line_revenue_usd,
    ROUND(i.quantity * COALESCE(p.unit_cost_usd, 0.0), 2) AS line_cogs_usd,
    ROUND(i.quantity * (i.unit_price_usd - COALESCE(p.unit_cost_usd, 0.0)), 2) AS line_margin_usd,
    i.updated_ts
FROM dedup_items AS i
LEFT JOIN silver.stg_products AS p
    ON i.product_id = p.product_id
WHERE i.rn = 1
