-- Model: gold.mart_customer_ltv_cohorts
-- Customer Lifetime Value, repeat behavior, and SCD2 version churn cohort mart
WITH customer_orders AS (
    SELECT
        f.customer_id,
        COUNT(DISTINCT f.order_id) AS lifetime_orders,
        ROUND(SUM(f.net_amount_usd), 2) AS lifetime_revenue_usd,
        ROUND(SUM(f.net_margin_usd), 2) AS lifetime_margin_usd,
        MIN(f.order_date) AS first_order_date,
        MAX(f.order_date) AS last_order_date
    FROM gold.fact_orders AS f
    WHERE f.order_status NOT IN ('CANCELLED', 'REFUNDED')
    GROUP BY f.customer_id
),
scd_counts AS (
    SELECT
        customer_id,
        MAX(version_num) AS scd2_version_count
    FROM silver.dim_customers_scd2
    GROUP BY customer_id
)
SELECT
    c.customer_id,
    c.region,
    c.loyalty_tier AS current_loyalty_tier,
    COALESCE(sc.scd2_version_count, 1) AS scd2_version_count,
    COALESCE(co.lifetime_orders, 0) AS lifetime_orders,
    COALESCE(co.lifetime_revenue_usd, 0.0) AS lifetime_revenue_usd,
    COALESCE(co.lifetime_margin_usd, 0.0) AS lifetime_margin_usd,
    ROUND(
        COALESCE(co.lifetime_revenue_usd, 0.0) / NULLIF(COALESCE(co.lifetime_orders, 0), 0),
        2
    ) AS avg_order_value_usd,
    CASE WHEN COALESCE(co.lifetime_orders, 0) >= 2 THEN TRUE ELSE FALSE END AS is_repeat_customer,
    co.first_order_date,
    co.last_order_date
FROM silver.dim_customers_scd2 AS c
LEFT JOIN customer_orders AS co
    ON c.customer_id = co.customer_id
LEFT JOIN scd_counts AS sc
    ON c.customer_id = sc.customer_id
WHERE c.is_current = TRUE
ORDER BY lifetime_revenue_usd DESC
