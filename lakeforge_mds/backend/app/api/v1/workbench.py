from __future__ import annotations

from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import AuthContext, require_permission
from app.core.security import Permission
from app.domain.schemas import ApiResponse, SqlWorkbenchRequest, SqlWorkbenchResult
from app.services.catalog_service import CatalogAndWorkbenchService

router = APIRouter(prefix="/workbench", tags=["AST-Validated SQL Workbench"])

SAMPLE_QUERIES: List[Dict[str, str]] = [
    {
        "title": "Daily Revenue & Margin by Channel (Gold Mart)",
        "layer": "gold",
        "sql": "SELECT order_date, channel, customer_region, order_count, net_revenue_usd, net_margin_usd, avg_order_value_usd\nFROM gold.mart_revenue_daily\nORDER BY order_date DESC, net_revenue_usd DESC\nLIMIT 25",
    },
    {
        "title": "Top Customer LTV Cohorts & SCD2 Evolution (Gold Mart)",
        "layer": "gold",
        "sql": "SELECT customer_id, region, current_loyalty_tier, scd2_version_count, lifetime_orders, lifetime_revenue_usd, is_repeat_customer\nFROM gold.mart_customer_ltv_cohorts\nORDER BY lifetime_revenue_usd DESC\nLIMIT 20",
    },
    {
        "title": "Warehouse Stock Ledger & Low-Stock Alerts (Gold Fact)",
        "layer": "gold",
        "sql": "SELECT warehouse_code, sku_code, category, movement_type, qty_delta, running_stock_balance, stock_valuation_usd, is_low_stock_alert\nFROM gold.fact_inventory_ledger\nORDER BY movement_ts DESC\nLIMIT 25",
    },
    {
        "title": "GitHub DORA Engineering Velocity (Gold Mart)",
        "layer": "gold",
        "sql": "SELECT repo_full_name, activity_date, total_prs, merged_prs, merge_rate_pct, avg_lead_time_hours, median_lead_time_hours, active_contributors\nFROM gold.mart_dora_engineering_metrics\nORDER BY activity_date DESC\nLIMIT 25",
    },
    {
        "title": "SCD Type 2 Customer History & PII Masking Check (Silver)",
        "layer": "silver",
        "sql": "SELECT customer_id, full_name, email, phone, region, loyalty_tier, version_num, is_current, valid_from, valid_to\nFROM silver.dim_customers_scd2\nORDER BY customer_id, version_num DESC\nLIMIT 25",
    },
]


@router.get("/samples", response_model=ApiResponse[List[Dict[str, str]]])
def list_sample_queries(
    _auth: AuthContext = Depends(require_permission(Permission.RUN_SQL_WORKBENCH)),
) -> ApiResponse[List[Dict[str, str]]]:
    return ApiResponse(message="Sample Lakehouse SQL queries retrieved.", data=SAMPLE_QUERIES)


@router.post("/query", response_model=ApiResponse[SqlWorkbenchResult])
def run_workbench_query(
    payload: SqlWorkbenchRequest,
    auth: AuthContext = Depends(require_permission(Permission.RUN_SQL_WORKBENCH)),
) -> ApiResponse[SqlWorkbenchResult]:
    svc = CatalogAndWorkbenchService()
    try:
        result = svc.execute_workbench_query(
            tenant_id=auth.tenant_id,
            user_role=auth.role,
            sql=payload.sql,
            limit=payload.limit,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"DuckDB query execution failed: {exc}",
        )
    return ApiResponse(message="Read-only query executed successfully.", data=result)
