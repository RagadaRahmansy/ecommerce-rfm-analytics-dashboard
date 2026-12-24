-- Model: gold.mart_dora_engineering_metrics
-- Executive DORA Engineering Velocity Mart: PR Throughput, Merge Rate %, Lead Time (hours), Active Contributors
WITH contributor_meta AS (
    SELECT
        author_login,
        author_association AS current_association
    FROM silver.dim_contributors_scd2
    WHERE is_current = TRUE
)
SELECT
    p.repo_full_name,
    p.created_date AS activity_date,
    COUNT(DISTINCT p.pr_uid) AS total_prs,
    COUNT(DISTINCT p.pr_uid) FILTER (WHERE p.lifecycle_status = 'MERGED') AS merged_prs,
    COUNT(DISTINCT p.pr_uid) FILTER (WHERE p.lifecycle_status = 'OPEN') AS open_prs,
    COUNT(DISTINCT p.pr_uid) FILTER (WHERE p.lifecycle_status = 'CLOSED_UNMERGED') AS closed_unmerged_prs,
    ROUND(
        100.0 * COUNT(DISTINCT p.pr_uid) FILTER (WHERE p.lifecycle_status = 'MERGED')
        / NULLIF(COUNT(DISTINCT p.pr_uid), 0),
        2
    ) AS merge_rate_pct,
    ROUND(AVG(p.lead_time_hours), 2) AS avg_lead_time_hours,
    ROUND(MEDIAN(p.lead_time_hours), 2) AS median_lead_time_hours,
    COUNT(DISTINCT p.author_login) AS active_contributors,
    COUNT(DISTINCT p.author_login) FILTER (
        WHERE cm.current_association IN ('MEMBER', 'OWNER', 'COLLABORATOR')
    ) AS core_maintainers_active
FROM silver.stg_github_prs AS p
LEFT JOIN contributor_meta AS cm
    ON p.author_login = cm.author_login
GROUP BY
    p.repo_full_name,
    p.created_date
ORDER BY
    p.created_date DESC,
    total_prs DESC
