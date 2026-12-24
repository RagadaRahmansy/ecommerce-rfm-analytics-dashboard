-- Model: silver.stg_inventory_ledger
-- Append-only warehouse stock movement ledger computing running stock-on-hand
WITH dedup_movements AS (
    SELECT
        m.movement_id,
        m.warehouse_code,
        m.product_id,
        m.movement_type,
        CAST(m.qty_delta AS BIGINT) AS qty_delta,
        m.reference_doc,
        CAST(m.movement_ts AS TIMESTAMPTZ) AS movement_ts,
        ROW_NUMBER() OVER (
            PARTITION BY m.movement_id
            ORDER BY m._ingested_at DESC
        ) AS rn
    FROM bronze.inventory_movements AS m
    WHERE m.movement_id IS NOT NULL
)
SELECT
    m.movement_id,
    m.warehouse_code,
    m.product_id,
    p.sku_code,
    p.category,
    m.movement_type,
    m.qty_delta,
    SUM(m.qty_delta) OVER (
        PARTITION BY m.warehouse_code, m.product_id
        ORDER BY m.movement_ts ASC, m.movement_id ASC
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS running_stock_balance,
    COALESCE(p.unit_cost_usd, 0.0) AS unit_cost_usd,
    m.reference_doc,
    m.movement_ts,
    CAST(m.movement_ts AS DATE) AS movement_date
FROM dedup_movements AS m
LEFT JOIN silver.stg_products AS p
    ON m.product_id = p.product_id
WHERE m.rn = 1
