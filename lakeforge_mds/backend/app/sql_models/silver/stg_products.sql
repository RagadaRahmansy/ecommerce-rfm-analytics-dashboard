-- Model: silver.stg_products
-- Deduplicated product catalog enriched with gross unit margin
WITH ranked_products AS (
    SELECT
        p.product_id,
        p.sku_code,
        p.product_name,
        p.category,
        CAST(p.unit_cost AS DOUBLE) AS unit_cost_usd,
        CAST(p.list_price AS DOUBLE) AS list_price_usd,
        CAST(p.updated_at AS TIMESTAMPTZ) AS updated_ts,
        ROW_NUMBER() OVER (
            PARTITION BY p.product_id
            ORDER BY CAST(p.updated_at AS TIMESTAMPTZ) DESC, p._ingested_at DESC
        ) AS rn
    FROM bronze.products AS p
    WHERE p.product_id IS NOT NULL
)
SELECT
    product_id,
    sku_code,
    product_name,
    category,
    unit_cost_usd,
    list_price_usd,
    ROUND(list_price_usd - unit_cost_usd, 2) AS unit_margin_usd,
    ROUND(
        (list_price_usd - unit_cost_usd) / NULLIF(list_price_usd, 0.0),
        4
    ) AS gross_margin_pct,
    updated_ts
FROM ranked_products
WHERE rn = 1
