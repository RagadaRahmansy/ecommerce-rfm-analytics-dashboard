-- Model: gold.dim_date
-- Conformed calendar dimension for OLAP star schema
WITH date_bounds AS (
    SELECT
        COALESCE(MIN(order_date), CURRENT_DATE - INTERVAL 30 DAY) AS min_dt,
        COALESCE(MAX(order_date), CURRENT_DATE) AS max_dt
    FROM silver.stg_orders
),
date_series AS (
    SELECT CAST(gs AS DATE) AS full_date
    FROM date_bounds,
    GENERATE_SERIES(min_dt - INTERVAL 7 DAY, max_dt + INTERVAL 7 DAY, INTERVAL 1 DAY) AS t(gs)
)
SELECT
    CAST(STRFTIME(full_date, '%Y%m%d') AS INTEGER) AS date_key,
    full_date,
    EXTRACT(YEAR FROM full_date) AS year_num,
    EXTRACT(QUARTER FROM full_date) AS quarter_num,
    EXTRACT(MONTH FROM full_date) AS month_num,
    STRFTIME(full_date, '%Y-%m') AS year_month,
    EXTRACT(DAY FROM full_date) AS day_of_month,
    STRFTIME(full_date, '%A') AS day_name,
    CASE WHEN EXTRACT(ISODOW FROM full_date) IN (6, 7) THEN TRUE ELSE FALSE END AS is_weekend
FROM date_series
ORDER BY full_date ASC
