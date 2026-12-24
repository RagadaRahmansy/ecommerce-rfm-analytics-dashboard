-- Model: gold.fact_orders
-- Idempotent OLAP order fact table joined point-in-time to SCD Type 2 customer dimension
WITH item_totals AS (
    SELECT
        order_id,
        SUM(quantity) AS total_units,
        ROUND(SUM(line_cogs_usd), 2) AS total_cogs_usd,
        ROUND(SUM(line_margin_usd), 2) AS estimated_item_margin_usd
    FROM silver.stg_order_items
    GROUP BY order_id
),
current_customers AS (
    SELECT customer_id, customer_sk, loyalty_tier, region
    FROM silver.dim_customers_scd2
    WHERE is_current = TRUE
)
SELECT
    o.order_id,
    CAST(STRFTIME(o.order_date, '%Y%m%d') AS INTEGER) AS date_key,
    o.order_date,
    o.order_ts,
    o.customer_id,
    COALESCE(c_pit.customer_sk, c_cur.customer_sk) AS customer_sk,
    COALESCE(c_pit.loyalty_tier, c_cur.loyalty_tier, 'UNKNOWN') AS customer_tier_at_order,
    COALESCE(c_pit.region, c_cur.region, 'UNKNOWN') AS customer_region,
    o.order_status,
    o.channel,
    o.currency,
    o.payment_provider,
    o.payment_status,
    COALESCE(it.total_units, 0) AS total_units,
    o.gross_amount_usd,
    o.discount_amount_usd,
    o.net_amount_usd,
    COALESCE(it.total_cogs_usd, 0.0) AS total_cogs_usd,
    ROUND(o.net_amount_usd - COALESCE(it.total_cogs_usd, 0.0), 2) AS net_margin_usd,
    o.settled_amount_usd,
    o.settlement_gap_usd
FROM silver.stg_orders AS o
LEFT JOIN item_totals AS it
    ON o.order_id = it.order_id
LEFT JOIN silver.dim_customers_scd2 AS c_pit
    ON o.customer_id = c_pit.customer_id
    AND o.order_ts >= c_pit.valid_from
    AND o.order_ts < c_pit.valid_to
LEFT JOIN current_customers AS c_cur
    ON o.customer_id = c_cur.customer_id
