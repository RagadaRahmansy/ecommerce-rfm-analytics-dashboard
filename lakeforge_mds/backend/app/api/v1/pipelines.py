from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_permission
from app.core.logging import logger
from app.core.security import Permission, has_permission
from app.domain.schemas import (
    ApiResponse,
    ChaosProfile,
    SyncGitHubRequest,
    TriggerPipelineRequest,
)
from app.repositories.db import get_db
from app.repositories.metadata_repo import MetadataRepository
from app.services.catalog_service import CatalogAndWorkbenchService
from app.services.orchestrator_service import DagOrchestratorService

router = APIRouter(prefix="/pipelines", tags=["Pipelines & DAG Orchestrator"])


def _serialize_run(run) -> Dict[str, Any]:
    return {
        "id": run.id,
        "tenant_id": run.tenant_id,
        "trigger_mode": run.trigger_mode,
        "chaos_profile": run.chaos_profile,
        "schema_policy": run.schema_policy,
        "status": run.status,
        "quality_gate_passed": run.quality_gate_passed,
        "total_rows_ingested": run.total_rows_ingested,
        "total_rows_quarantined": run.total_rows_quarantined,
        "duration_ms": run.duration_ms,
        "summary": json.loads(run.summary_json or "{}"),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


@router.get("/overview", response_model=ApiResponse[Dict[str, Any]])
def get_overview(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    meta = MetadataRepository()
    catalog_svc = CatalogAndWorkbenchService()

    runs = meta.list_pipeline_runs(db, auth.tenant_id, limit=20)
    watermarks = meta.list_watermarks(db, auth.tenant_id)
    open_dlq = meta.list_quarantine_batches(db, auth.tenant_id, status="OPEN")
    catalog = catalog_svc.list_catalog(db, auth.tenant_id)

    layer_rows = {"bronze": 0, "silver": 0, "gold": 0}
    layer_bytes = {"bronze": 0, "silver": 0, "gold": 0}
    for item in catalog:
        lyr = item["layer"]
        if lyr in layer_rows:
            layer_rows[lyr] += int(item["row_count"])
            layer_bytes[lyr] += int(item["size_bytes"])

    passed_runs = sum(1 for r in runs if r.quality_gate_passed)
    pass_rate = round((passed_runs / len(runs)) * 100.0, 1) if runs else 100.0

    # Pull executive Gold KPIs if Gold mart exists
    gold_kpis: Dict[str, Any] = {
        "total_net_revenue_usd": 0.0,
        "total_net_margin_usd": 0.0,
        "total_orders": 0,
        "active_customers": 0,
        "avg_order_value_usd": 0.0,
        "daily_trend": [],
    }
    try:
        res = catalog_svc.execute_workbench_query(
            tenant_id=auth.tenant_id,
            user_role=auth.role,
            sql="""
            SELECT
                order_date,
                SUM(order_count) AS orders,
                ROUND(SUM(net_revenue_usd), 2) AS net_revenue_usd,
                ROUND(SUM(net_margin_usd), 2) AS net_margin_usd
            FROM gold.mart_revenue_daily
            GROUP BY order_date
            ORDER BY order_date ASC
            """,
            limit=30,
        )
        gold_kpis["daily_trend"] = res.rows
        tot_rev = sum(float(r["net_revenue_usd"] or 0) for r in res.rows)
        tot_margin = sum(float(r["net_margin_usd"] or 0) for r in res.rows)
        tot_ord = sum(int(r["orders"] or 0) for r in res.rows)
        gold_kpis["total_net_revenue_usd"] = round(tot_rev, 2)
        gold_kpis["total_net_margin_usd"] = round(tot_margin, 2)
        gold_kpis["total_orders"] = tot_ord
        gold_kpis["avg_order_value_usd"] = round(tot_rev / tot_ord, 2) if tot_ord > 0 else 0.0
    except Exception as exc:
        logger.warning("Gold KPI query unavailable (Gold mart not materialized yet?): %s", exc)

    return ApiResponse(
        message="Lakehouse command center overview loaded.",
        data={
            "tenant_slug": auth.tenant_slug,
            "total_runs": len(runs),
            "quality_gate_pass_rate_pct": pass_rate,
            "open_quarantine_batches": len(open_dlq),
            "open_quarantine_rows": sum(q.row_count for q in open_dlq),
            "layer_rows": layer_rows,
            "layer_bytes": layer_bytes,
            "active_watermarks": len(watermarks),
            "latest_run": _serialize_run(runs[0]) if runs else None,
            "recent_runs": [_serialize_run(r) for r in runs[:8]],
            "gold_kpis": gold_kpis,
        },
    )


@router.get("/dag", response_model=ApiResponse[Dict[str, Any]])
def get_dag_blueprint(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    orch = DagOrchestratorService()
    meta = MetadataRepository()
    blueprint = orch.get_dag_blueprint()

    runs = meta.list_pipeline_runs(db, auth.tenant_id, limit=1)
    latest_tasks: Dict[str, Any] = {}
    if runs:
        for t in meta.list_task_runs(db, auth.tenant_id, runs[0].id):
            latest_tasks[t.asset_id] = {
                "status": t.status,
                "rows_in": t.rows_in,
                "rows_out": t.rows_out,
                "rows_quarantined": t.rows_quarantined,
                "duration_ms": t.duration_ms,
                "sla_breached": t.sla_breached,
                "message": t.message,
            }

    for node in blueprint["nodes"]:
        node["latest_execution"] = latest_tasks.get(node["asset_id"])

    return ApiResponse(message="Medallion DAG blueprint retrieved.", data=blueprint)


@router.post("/trigger", response_model=ApiResponse[Dict[str, Any]])
def trigger_pipeline(
    payload: TriggerPipelineRequest,
    auth: AuthContext = Depends(require_permission(Permission.TRIGGER_PIPELINE)),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    if payload.chaos_profile != ChaosProfile.CLEAN and not has_permission(
        auth.role, Permission.INJECT_CHAOS
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role '{auth.role}' is not permitted to inject chaos scenarios.",
        )

    orch = DagOrchestratorService()
    try:
        run = orch.execute_pipeline(
            db,
            tenant_id=auth.tenant_id,
            actor_user_id=auth.user_id,
            request=payload,
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Pipeline execution aborted: {exc}",
        )

    meta = MetadataRepository()
    tasks = meta.list_task_runs(db, auth.tenant_id, run.id)
    return ApiResponse(
        message=f"Pipeline run finished with status: {run.status}.",
        data={
            "run": _serialize_run(run),
            "tasks": [
                {
                    "id": t.id,
                    "asset_id": t.asset_id,
                    "layer": t.layer,
                    "status": t.status,
                    "attempts": t.attempts,
                    "rows_in": t.rows_in,
                    "rows_out": t.rows_out,
                    "rows_quarantined": t.rows_quarantined,
                    "duration_ms": t.duration_ms,
                    "sla_breached": t.sla_breached,
                    "message": t.message,
                }
                for t in tasks
            ],
        },
    )


@router.post("/sync-github", response_model=ApiResponse[Dict[str, Any]])
def sync_github_repositories(
    payload: SyncGitHubRequest,
    auth: AuthContext = Depends(require_permission(Permission.TRIGGER_PIPELINE)),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    orch = DagOrchestratorService()
    try:
        run, telemetry = orch.execute_github_sync(
            db,
            tenant_id=auth.tenant_id,
            actor_user_id=auth.user_id,
            request=payload,
        )
        db.commit()
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"GitHub REST API sync failed: {exc}",
        )

    meta = MetadataRepository()
    tasks = meta.list_task_runs(db, auth.tenant_id, run.id)
    return ApiResponse(
        message=f"GitHub REST API sync finished with status: {run.status}.",
        data={
            "run": _serialize_run(run),
            "telemetry": telemetry,
            "tasks": [
                {
                    "id": t.id,
                    "asset_id": t.asset_id,
                    "layer": t.layer,
                    "status": t.status,
                    "rows_in": t.rows_in,
                    "rows_out": t.rows_out,
                    "rows_quarantined": t.rows_quarantined,
                    "duration_ms": t.duration_ms,
                    "message": t.message,
                }
                for t in tasks
            ],
        },
    )


@router.get("/runs", response_model=ApiResponse[List[Dict[str, Any]]])
def list_runs(
    limit: int = 25,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    meta = MetadataRepository()
    runs = meta.list_pipeline_runs(db, auth.tenant_id, limit=min(limit, 100))
    return ApiResponse(
        message="Pipeline run history loaded.",
        data=[_serialize_run(r) for r in runs],
    )


@router.get("/runs/{run_id}", response_model=ApiResponse[Dict[str, Any]])
def get_run_detail(
    run_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    meta = MetadataRepository()
    run = meta.get_pipeline_run(db, auth.tenant_id, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pipeline run not found.")
    tasks = meta.list_task_runs(db, auth.tenant_id, run.id)
    checks = meta.list_quality_results(db, auth.tenant_id, run_id=run.id)
    return ApiResponse(
        message="Pipeline run details retrieved.",
        data={
            "run": _serialize_run(run),
            "tasks": [
                {
                    "id": t.id,
                    "asset_id": t.asset_id,
                    "layer": t.layer,
                    "status": t.status,
                    "attempts": t.attempts,
                    "rows_in": t.rows_in,
                    "rows_out": t.rows_out,
                    "rows_quarantined": t.rows_quarantined,
                    "duration_ms": t.duration_ms,
                    "sla_breached": t.sla_breached,
                    "message": t.message,
                }
                for t in tasks
            ],
            "quality_checks": [
                {
                    "id": c.id,
                    "asset_id": c.asset_id,
                    "rule_name": c.rule_name,
                    "rule_type": c.rule_type,
                    "severity": c.severity,
                    "passed": c.passed,
                    "metric_value": c.metric_value,
                    "threshold_desc": c.threshold_desc,
                    "failed_samples": json.loads(c.failed_sample_json or "[]"),
                }
                for c in checks
            ],
        },
    )


@router.get("/watermarks", response_model=ApiResponse[List[Dict[str, Any]]])
def list_watermarks(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    meta = MetadataRepository()
    wms = meta.list_watermarks(db, auth.tenant_id)
    return ApiResponse(
        message="High-watermark cursors retrieved.",
        data=[
            {
                "source_table": w.source_table,
                "watermark_column": w.watermark_column,
                "last_watermark_value": w.last_watermark_value,
                "last_run_id": w.last_run_id,
                "total_rows_ingested": w.total_rows_ingested,
                "updated_at": w.updated_at.isoformat() if w.updated_at else None,
            }
            for w in wms
        ],
    )
