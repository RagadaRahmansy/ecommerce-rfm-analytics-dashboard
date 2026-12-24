-- Model: silver.dim_contributors_scd2
-- SCD Type 2 GitHub Contributor Dimension tracking author_association changes over time
WITH commit_emails AS (
    SELECT
        author_login,
        ANY_VALUE(author_email) AS author_email
    FROM bronze.github_commits
    WHERE author_login IS NOT NULL
    GROUP BY author_login
),
pr_events AS (
    SELECT
        p.author_login,
        p.author_association,
        COALESCE(ce.author_email, CONCAT(p.author_login, '@users.noreply.github.com')) AS author_email,
        CAST(p.updated_at AS TIMESTAMPTZ) AS observed_ts,
        MD5(CONCAT_WS('|', p.author_login, p.author_association)) AS row_hash,
        p._ingested_at
    FROM bronze.github_pull_requests AS p
    LEFT JOIN commit_emails AS ce
        ON p.author_login = ce.author_login
    WHERE p.author_login IS NOT NULL
),
dedup_ts AS (
    SELECT
        author_login,
        author_association,
        author_email,
        observed_ts,
        row_hash,
        ROW_NUMBER() OVER (
            PARTITION BY author_login, observed_ts
            ORDER BY _ingested_at DESC
        ) AS rn
    FROM pr_events
),
flagged AS (
    SELECT
        author_login,
        author_association,
        author_email,
        observed_ts,
        row_hash,
        LAG(row_hash) OVER (
            PARTITION BY author_login
            ORDER BY observed_ts ASC
        ) AS prev_hash
    FROM dedup_ts
    WHERE rn = 1
),
versions AS (
    SELECT
        author_login,
        author_association,
        author_email,
        row_hash,
        observed_ts AS valid_from,
        LEAD(observed_ts) OVER (
            PARTITION BY author_login
            ORDER BY observed_ts ASC
        ) AS next_valid_from,
        ROW_NUMBER() OVER (
            PARTITION BY author_login
            ORDER BY observed_ts ASC
        ) AS version_num
    FROM flagged
    WHERE prev_hash IS NULL OR prev_hash <> row_hash
)
SELECT
    MD5(CONCAT(author_login, '|', CAST(version_num AS VARCHAR))) AS contributor_sk,
    author_login,
    author_association,
    author_email,
    SHA256(LOWER(TRIM(author_email))) AS email_hash,
    version_num,
    valid_from,
    COALESCE(next_valid_from, TIMESTAMP '9999-12-31 23:59:59+00') AS valid_to,
    CASE WHEN next_valid_from IS NULL THEN TRUE ELSE FALSE END AS is_current,
    row_hash
FROM versions
