-- Model: silver.stg_github_prs
-- Deduplicated GitHub Pull Requests with DORA lead/cycle time calculation in hours
WITH dedup_prs AS (
    SELECT
        p.pr_uid,
        p.repo_full_name,
        CAST(p.pr_number AS BIGINT) AS pr_number,
        p.title,
        p.state,
        CASE WHEN LOWER(p.is_draft) = 'true' THEN TRUE ELSE FALSE END AS is_draft,
        p.author_login,
        p.author_association,
        p.base_branch,
        CAST(p.created_at AS TIMESTAMPTZ) AS created_ts,
        CAST(p.updated_at AS TIMESTAMPTZ) AS updated_ts,
        CAST(p.closed_at AS TIMESTAMPTZ) AS closed_ts,
        CAST(p.merged_at AS TIMESTAMPTZ) AS merged_ts,
        ROW_NUMBER() OVER (
            PARTITION BY p.pr_uid
            ORDER BY CAST(p.updated_at AS TIMESTAMPTZ) DESC, p._ingested_at DESC
        ) AS rn
    FROM bronze.github_pull_requests AS p
    WHERE p.pr_uid IS NOT NULL
)
SELECT
    pr_uid,
    repo_full_name,
    pr_number,
    title,
    state,
    is_draft,
    CASE
        WHEN merged_ts IS NOT NULL THEN 'MERGED'
        WHEN state = 'closed' THEN 'CLOSED_UNMERGED'
        WHEN is_draft THEN 'DRAFT'
        ELSE 'OPEN'
    END AS lifecycle_status,
    author_login,
    author_association,
    base_branch,
    created_ts,
    CAST(created_ts AS DATE) AS created_date,
    updated_ts,
    closed_ts,
    merged_ts,
    CASE
        WHEN merged_ts IS NOT NULL THEN
            ROUND(GREATEST(EXTRACT(EPOCH FROM (merged_ts - created_ts)) / 3600.0, 0.0), 2)
        ELSE NULL
    END AS lead_time_hours
FROM dedup_prs
WHERE rn = 1
