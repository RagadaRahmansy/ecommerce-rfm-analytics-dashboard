-- Model: silver.stg_orders
-- Deduplicated omnichannel orders normalized to USD and reconciled against payment events
WITH dedup_orders AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.order_status,
        o.channel,
        o.currency,
        CAST(o.gross_amount AS DOUBLE) AS gross_amount_local,
        CAST(o.discount_amount AS DOUBLE) AS discount_amount_local,
        CAST(o.order_ts AS TIMESTAMPTZ) AS order_ts,
        CAST(o.updated_at AS TIMESTAMPTZ) AS updated_ts,
        ROW_NUMBER() OVER (
            PARTITION BY o.order_id
            ORDER BY CAST(o.updated_at AS TIMESTAMPTZ) DESC, o._ingested_at DESC
        ) AS rn
    FROM bronze.orders AS o
    WHERE o.order_id IS NOT NULL
),
dedup_payments AS (
    SELECT
        p.payment_event_id,
        p.order_id,
        p.provider AS payment_provider,
        p.payment_status,
        CAST(p.settled_amount AS DOUBLE) AS settled_amount_local,
        CAST(p.event_ts AS TIMESTAMPTZ) AS payment_ts,
        ROW_NUMBER() OVER (
            PARTITION BY p.order_id
            ORDER BY CAST(p.event_ts AS TIMESTAMPTZ) DESC, p._ingested_at DESC
        ) AS rn
    FROM bronze.payment_events AS p
    WHERE p.order_id IS NOT NULL
),
normalized AS (
    SELECT
        o.order_id,
        o.customer_id,
        o.order_status,
        o.channel,
        o.currency,
        CASE o.currency
            WHEN 'USD' THEN 1.0
            WHEN 'EUR' THEN 1.087
            WHEN 'SGD' THEN 0.746
            WHEN 'IDR' THEN 0.00006329
            ELSE 1.0
        END AS fx_rate_to_usd,
        o.gross_amount_local,
        o.discount_amount_local,
        GREATEST(o.gross_amount_local - o.discount_amount_local, 0.0) AS net_amount_local,
        o.order_ts,
        CAST(o.order_ts AS DATE) AS order_date,
        o.updated_ts,
        COALESCE(p.payment_provider, 'UNASSIGNED') AS payment_provider,
        COALESCE(p.payment_status, 'PENDING') AS payment_status,
        COALESCE(p.settled_amount_local, 0.0) AS settled_amount_local
    FROM dedup_orders AS o
    LEFT JOIN dedup_payments AS p
        ON o.order_id = p.order_id
        AND p.rn = 1
    WHERE o.rn = 1
)
SELECT
    order_id,
    customer_id,
    order_status,
    channel,
    currency,
    ROUND(gross_amount_local * fx_rate_to_usd, 2) AS gross_amount_usd,
    ROUND(discount_amount_local * fx_rate_to_usd, 2) AS discount_amount_usd,
    ROUND(net_amount_local * fx_rate_to_usd, 2) AS net_amount_usd,
    ROUND(settled_amount_local * fx_rate_to_usd, 2) AS settled_amount_usd,
    ROUND((net_amount_local - settled_amount_local) * fx_rate_to_usd, 2) AS settlement_gap_usd,
    payment_provider,
    payment_status,
    order_ts,
    order_date,
    updated_ts
FROM normalized
