from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.metadata_models import QualityCheckResult
from app.repositories.lakehouse_repo import LakehouseRepository
from app.repositories.metadata_repo import MetadataRepository


@dataclass
class QualityGateReport:
    passed: bool
    critical_failures: int
    warnings: int
    total_checks: int
    results: List[QualityCheckResult]


class DataQualityService:
    """Automated Data Quality Gatekeeper acting as circuit breaker before Gold layer."""

    def __init__(self, lakehouse: Optional[LakehouseRepository] = None) -> None:
        self.lakehouse = lakehouse or LakehouseRepository()
        self.meta_repo = MetadataRepository()

    def evaluate_silver_gate(
        self,
        db: Session,
        *,
        tenant_id: str,
        run_id: str,
    ) -> QualityGateReport:
        con = self.lakehouse.create_duckdb_session(tenant_id, allowed_layers=["bronze", "silver"])
        results: List[QualityCheckResult] = []
        try:
            checks_spec = [
                # 1. Primary Key Uniqueness
                (
                    "silver.stg_orders",
                    "orders_pk_unique",
                    "UNIQUENESS",
                    "CRITICAL",
                    "SELECT COUNT(*) - COUNT(DISTINCT order_id) FROM silver.stg_orders",
                    "SELECT order_id, COUNT(*) AS cnt FROM silver.stg_orders GROUP BY order_id HAVING COUNT(*) > 1 LIMIT 5",
                    0.0,
                    "Duplicate order_id count == 0",
                ),
                (
                    "silver.dim_customers_scd2",
                    "customers_scd2_single_current_row",
                    "UNIQUENESS",
                    "CRITICAL",
                    "SELECT COUNT(*) FROM (SELECT customer_id FROM silver.dim_customers_scd2 WHERE is_current = TRUE GROUP BY customer_id HAVING COUNT(*) > 1)",
                    "SELECT customer_id, COUNT(*) AS active_versions FROM silver.dim_customers_scd2 WHERE is_current = TRUE GROUP BY customer_id HAVING COUNT(*) > 1 LIMIT 5",
                    0.0,
                    "Each customer must have exactly 1 active SCD2 row",
                ),
                # 2. Referential Integrity (Orphan FK detection -> catches POISON_PILL orphan orders!)
                (
                    "silver.stg_orders",
                    "orders_customer_fk_integrity",
                    "REFERENTIAL_INTEGRITY",
                    "CRITICAL",
                    """
                    SELECT COUNT(*)
                    FROM silver.stg_orders AS o
                    LEFT JOIN silver.dim_customers_scd2 AS c
                        ON o.customer_id = c.customer_id AND c.is_current = TRUE
                    WHERE c.customer_id IS NULL
                    """,
                    """
                    SELECT o.order_id, o.customer_id, o.net_amount_usd
                    FROM silver.stg_orders AS o
                    LEFT JOIN silver.dim_customers_scd2 AS c
                        ON o.customer_id = c.customer_id AND c.is_current = TRUE
                    WHERE c.customer_id IS NULL
                    LIMIT 5
                    """,
                    0.0,
                    "Orphan customer_id count == 0",
                ),
                (
                    "silver.stg_order_items",
                    "order_items_product_fk_integrity",
                    "REFERENTIAL_INTEGRITY",
                    "CRITICAL",
                    """
                    SELECT COUNT(*)
                    FROM silver.stg_order_items AS oi
                    LEFT JOIN silver.stg_products AS p
                        ON oi.product_id = p.product_id
                    WHERE p.product_id IS NULL
                    """,
                    """
                    SELECT oi.order_item_id, oi.product_id
                    FROM silver.stg_order_items AS oi
                    LEFT JOIN silver.stg_products AS p
                        ON oi.product_id = p.product_id
                    WHERE p.product_id IS NULL
                    LIMIT 5
                    """,
                    0.0,
                    "Orphan product_id count == 0",
                ),
                # 3. Domain Financial Range Checks
                (
                    "silver.stg_orders",
                    "orders_non_negative_net_amount",
                    "RANGE_CHECK",
                    "CRITICAL",
                    "SELECT COUNT(*) FROM silver.stg_orders WHERE net_amount_usd < 0 OR gross_amount_usd < 0",
                    "SELECT order_id, gross_amount_usd, net_amount_usd FROM silver.stg_orders WHERE net_amount_usd < 0 OR gross_amount_usd < 0 LIMIT 5",
                    0.0,
                    "Zero negative financial amounts",
                ),
                # 4. Non-empty dataset check
                (
                    "silver.stg_orders",
                    "orders_non_empty_table",
                    "COMPLETENESS",
                    "CRITICAL",
                    "SELECT CASE WHEN COUNT(*) > 0 THEN 0 ELSE 1 END FROM silver.stg_orders",
                    "SELECT COUNT(*) AS row_count FROM silver.stg_orders",
                    0.0,
                    "Table must contain >= 1 row",
                ),
                # 5. Soft Warning: Payment settlement gap monitoring
                (
                    "silver.stg_orders",
                    "orders_settlement_gap_warn",
                    "RECONCILIATION",
                    "WARN",
                    "SELECT COUNT(*) FROM silver.stg_orders WHERE order_status = 'DELIVERED' AND ABS(settlement_gap_usd) > 1.0",
                    "SELECT order_id, net_amount_usd, settled_amount_usd, settlement_gap_usd FROM silver.stg_orders WHERE order_status = 'DELIVERED' AND ABS(settlement_gap_usd) > 1.0 LIMIT 5",
                    0.0,
                    "Delivered orders should settle within $1.00 tolerance",
                ),
            ]

            for asset_id, rule_name, rule_type, severity, metric_sql, sample_sql, max_allowed, desc in checks_spec:
                metric_val = float(con.execute(metric_sql).fetchone()[0] or 0)
                passed = metric_val <= max_allowed
                samples: List[Dict[str, Any]] = []
                if not passed:
                    rel = con.execute(sample_sql)
                    col_names = [d[0] for d in rel.description]
                    samples = [dict(zip(col_names, row)) for row in rel.fetchall()]

                record = QualityCheckResult(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    asset_id=asset_id,
                    rule_name=rule_name,
                    rule_type=rule_type,
                    severity=severity,
                    passed=passed,
                    metric_value=metric_val,
                    threshold_desc=desc,
                    failed_sample_json=json.dumps(samples, default=str),
                )
                db.add(record)
                results.append(record)

            # 6. Statistical Volume Anomaly Check (Z-score vs rolling historical row counts)
            current_orders_cnt = int(con.execute("SELECT COUNT(*) FROM silver.stg_orders").fetchone()[0] or 0)
            history = self.meta_repo.list_historical_row_counts(db, tenant_id, "silver.stg_orders", limit=10)
            z_score = 0.0
            vol_passed = True
            if len(history) >= 3:
                mean_v = sum(history) / len(history)
                variance = sum((x - mean_v) ** 2 for x in history) / len(history)
                std_v = math.sqrt(variance)
                if std_v > 0:
                    z_score = round(abs(current_orders_cnt - mean_v) / std_v, 2)
                    vol_passed = z_score <= 3.5

            vol_record = QualityCheckResult(
                tenant_id=tenant_id,
                run_id=run_id,
                asset_id="silver.stg_orders",
                rule_name="orders_volume_zscore_anomaly",
                rule_type="VOLUME_ANOMALY",
                severity="WARN",
                passed=vol_passed,
                metric_value=z_score,
                threshold_desc=f"|Z-score| <= 3.5 vs last {len(history)} runs (current={current_orders_cnt})",
                failed_sample_json=json.dumps(
                    [] if vol_passed else [{"current_rows": current_orders_cnt, "history": history, "z_score": z_score}]
                ),
            )
            db.add(vol_record)
            results.append(vol_record)
            db.flush()
        finally:
            con.close()

        critical_failures = sum(1 for r in results if not r.passed and r.severity == "CRITICAL")
        warnings = sum(1 for r in results if not r.passed and r.severity == "WARN")
        return QualityGateReport(
            passed=(critical_failures == 0),
            critical_failures=critical_failures,
            warnings=warnings,
            total_checks=len(results),
            results=results,
        )

    def evaluate_github_gate(
        self,
        db: Session,
        *,
        tenant_id: str,
        run_id: str,
    ) -> QualityGateReport:
        """Automated Quality Gatekeeper for GitHub REST API Silver models."""
        con = self.lakehouse.create_duckdb_session(tenant_id, allowed_layers=["bronze", "silver"])
        results: List[QualityCheckResult] = []
        try:
            checks_spec = [
                (
                    "silver.stg_github_prs",
                    "github_prs_pk_unique",
                    "UNIQUENESS",
                    "CRITICAL",
                    "SELECT COUNT(*) - COUNT(DISTINCT pr_uid) FROM silver.stg_github_prs",
                    "SELECT pr_uid, COUNT(*) AS cnt FROM silver.stg_github_prs GROUP BY pr_uid HAVING COUNT(*) > 1 LIMIT 5",
                    0.0,
                    "Duplicate pr_uid count == 0",
                ),
                (
                    "silver.stg_github_prs",
                    "github_prs_non_negative_lead_time",
                    "RANGE_CHECK",
                    "CRITICAL",
                    "SELECT COUNT(*) FROM silver.stg_github_prs WHERE lead_time_hours < 0",
                    "SELECT pr_uid, created_ts, merged_ts, lead_time_hours FROM silver.stg_github_prs WHERE lead_time_hours < 0 LIMIT 5",
                    0.0,
                    "Zero negative PR cycle times",
                ),
                (
                    "silver.dim_contributors_scd2",
                    "contributors_scd2_single_current_row",
                    "UNIQUENESS",
                    "CRITICAL",
                    "SELECT COUNT(*) FROM (SELECT author_login FROM silver.dim_contributors_scd2 WHERE is_current = TRUE GROUP BY author_login HAVING COUNT(*) > 1)",
                    "SELECT author_login, COUNT(*) AS active_versions FROM silver.dim_contributors_scd2 WHERE is_current = TRUE GROUP BY author_login HAVING COUNT(*) > 1 LIMIT 5",
                    0.0,
                    "Each GitHub contributor must have exactly 1 active SCD2 row",
                ),
                (
                    "silver.stg_github_prs",
                    "github_prs_non_empty",
                    "COMPLETENESS",
                    "CRITICAL",
                    "SELECT CASE WHEN COUNT(*) > 0 THEN 0 ELSE 1 END FROM silver.stg_github_prs",
                    "SELECT COUNT(*) AS row_count FROM silver.stg_github_prs",
                    0.0,
                    "PR staging table must contain >= 1 row",
                ),
            ]

            for asset_id, rule_name, rule_type, severity, metric_sql, sample_sql, max_allowed, desc in checks_spec:
                metric_val = float(con.execute(metric_sql).fetchall()[0][0] or 0)
                passed = metric_val <= max_allowed
                samples: List[Dict[str, Any]] = []
                if not passed:
                    rel = con.execute(sample_sql)
                    col_names = [d[0] for d in rel.description]
                    samples = [dict(zip(col_names, row)) for row in rel.fetchall()]

                record = QualityCheckResult(
                    tenant_id=tenant_id,
                    run_id=run_id,
                    asset_id=asset_id,
                    rule_name=rule_name,
                    rule_type=rule_type,
                    severity=severity,
                    passed=passed,
                    metric_value=metric_val,
                    threshold_desc=desc,
                    failed_sample_json=json.dumps(samples, default=str),
                )
                db.add(record)
                results.append(record)
            db.flush()
        finally:
            con.close()

        critical_failures = sum(1 for r in results if not r.passed and r.severity == "CRITICAL")
        warnings = sum(1 for r in results if not r.passed and r.severity == "WARN")
        return QualityGateReport(
            passed=(critical_failures == 0),
            critical_failures=critical_failures,
            warnings=warnings,
            total_checks=len(results),
            results=results,
        )
