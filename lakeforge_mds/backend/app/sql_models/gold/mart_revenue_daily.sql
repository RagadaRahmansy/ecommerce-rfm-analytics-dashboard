-- Model: gold.mart_revenue_daily
-- Executive BI daily revenue, margin, AOV, and payment reconciliation mart
SELECT
    d.date_key,
    d.full_date AS order_date,
    d.year_month,
    f.channel,
    f.customer_region,
    COUNT(DISTINCT f.order_id) AS order_count,
    COUNT(DISTINCT f.customer_id) AS active_customers,
    SUM(f.total_units) AS units_sold,
    ROUND(SUM(f.gross_amount_usd), 2) AS gross_revenue_usd,
    ROUND(SUM(f.discount_amount_usd), 2) AS total_discounts_usd,
    ROUND(SUM(f.net_amount_usd), 2) AS net_revenue_usd,
    ROUND(SUM(f.net_margin_usd), 2) AS net_margin_usd,
    ROUND(SUM(f.net_amount_usd) / NULLIF(COUNT(DISTINCT f.order_id), 0), 2) AS avg_order_value_usd,
    ROUND(SUM(f.settled_amount_usd), 2) AS settled_revenue_usd,
    ROUND(SUM(f.settlement_gap_usd), 2) AS settlement_gap_usd
FROM gold.fact_orders AS f
INNER JOIN gold.dim_date AS d
    ON f.date_key = d.date_key
WHERE f.order_status NOT IN ('CANCELLED', 'REFUNDED')
GROUP BY
    d.date_key,
    d.full_date,
    d.year_month,
    f.channel,
    f.customer_region
ORDER BY
    d.full_date DESC,
    net_revenue_usd DESC
