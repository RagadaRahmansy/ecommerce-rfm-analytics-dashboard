-- Model: silver.dim_customers_scd2
-- Slowly Changing Dimension Type 2 for customer master history with row hash change detection
WITH raw_hashed AS (
    SELECT
        c.customer_id,
        c.full_name,
        c.email,
        c.phone,
        c.region,
        c.loyalty_tier,
        CAST(c.updated_at AS TIMESTAMPTZ) AS updated_ts,
        MD5(
            CONCAT_WS('|',
                COALESCE(c.full_name, ''),
                COALESCE(c.email, ''),
                COALESCE(c.phone, ''),
                COALESCE(c.region, ''),
                COALESCE(c.loyalty_tier, '')
            )
        ) AS row_hash,
        c._ingested_at
    FROM bronze.customers AS c
    WHERE c.customer_id IS NOT NULL
),
dedup_per_ts AS (
    SELECT
        customer_id,
        full_name,
        email,
        phone,
        region,
        loyalty_tier,
        updated_ts,
        row_hash,
        ROW_NUMBER() OVER (
            PARTITION BY customer_id, updated_ts
            ORDER BY _ingested_at DESC
        ) AS rn_ts
    FROM raw_hashed
),
change_flagged AS (
    SELECT
        customer_id,
        full_name,
        email,
        phone,
        region,
        loyalty_tier,
        updated_ts,
        row_hash,
        LAG(row_hash) OVER (
            PARTITION BY customer_id
            ORDER BY updated_ts ASC
        ) AS prev_row_hash
    FROM dedup_per_ts
    WHERE rn_ts = 1
),
scd_versions AS (
    SELECT
        customer_id,
        full_name,
        email,
        phone,
        region,
        loyalty_tier,
        row_hash,
        updated_ts AS valid_from,
        LEAD(updated_ts) OVER (
            PARTITION BY customer_id
            ORDER BY updated_ts ASC
        ) AS next_valid_from,
        ROW_NUMBER() OVER (
            PARTITION BY customer_id
            ORDER BY updated_ts ASC
        ) AS version_num
    FROM change_flagged
    WHERE prev_row_hash IS NULL OR prev_row_hash <> row_hash
)
SELECT
    MD5(CONCAT(customer_id, '|', CAST(version_num AS VARCHAR))) AS customer_sk,
    customer_id,
    full_name,
    email,
    SHA256(LOWER(TRIM(email))) AS email_hash,
    phone,
    region,
    loyalty_tier,
    version_num,
    valid_from,
    COALESCE(next_valid_from, TIMESTAMP '9999-12-31 23:59:59+00') AS valid_to,
    CASE WHEN next_valid_from IS NULL THEN TRUE ELSE FALSE END AS is_current,
    row_hash
FROM scd_versions
