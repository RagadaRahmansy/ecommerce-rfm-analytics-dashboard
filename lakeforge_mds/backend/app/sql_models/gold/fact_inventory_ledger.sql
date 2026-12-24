-- Model: gold.fact_inventory_ledger
-- Append-only inventory ledger fact with stock valuation and low-stock flags
SELECT
    l.movement_id,
    CAST(STRFTIME(l.movement_date, '%Y%m%d') AS INTEGER) AS date_key,
    l.movement_date,
    l.movement_ts,
    l.warehouse_code,
    l.product_id,
    l.sku_code,
    l.category,
    l.movement_type,
    l.qty_delta,
    l.running_stock_balance,
    ROUND(l.running_stock_balance * l.unit_cost_usd, 2) AS stock_valuation_usd,
    CASE WHEN l.running_stock_balance <= 15 THEN TRUE ELSE FALSE END AS is_low_stock_alert,
    l.reference_doc
FROM silver.stg_inventory_ledger AS l
