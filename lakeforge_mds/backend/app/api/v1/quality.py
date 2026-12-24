from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_permission
from app.core.security import Permission
from app.domain.schemas import ApiResponse, QuarantineActionRequest
from app.repositories.db import get_db
from app.repositories.ledger_repo import AuditLedgerRepository
from app.repositories.metadata_repo import MetadataRepository

router = APIRouter(prefix="/quality", tags=["Data Quality, Schema Registry & DLQ"])


@router.get("/checks", response_model=ApiResponse[List[Dict[str, Any]]])
def list_quality_checks(
    run_id: Optional[str] = None,
    limit: int = 80,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    meta = MetadataRepository()
    rows = meta.list_quality_results(db, auth.tenant_id, run_id=run_id, limit=min(limit, 200))
    return ApiResponse(
        message="Data quality check history loaded.",
        data=[
            {
                "id": c.id,
                "run_id": c.run_id,
                "asset_id": c.asset_id,
                "rule_name": c.rule_name,
                "rule_type": c.rule_type,
                "severity": c.severity,
                "passed": c.passed,
                "metric_value": c.metric_value,
                "threshold_desc": c.threshold_desc,
                "failed_samples": json.loads(c.failed_sample_json or "[]"),
                "evaluated_at": c.evaluated_at.isoformat() if c.evaluated_at else None,
            }
            for c in rows
        ],
    )


@router.get("/schemas", response_model=ApiResponse[List[Dict[str, Any]]])
def list_schema_registry(
    dataset_name: Optional[str] = None,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    meta = MetadataRepository()
    versions = meta.list_schema_versions(db, auth.tenant_id, dataset_name=dataset_name)
    return ApiResponse(
        message="Schema registry versions retrieved.",
        data=[
            {
                "id": v.id,
                "dataset_name": v.dataset_name,
                "version": v.version,
                "schema": json.loads(v.schema_json),
                "diff_summary": json.loads(v.diff_summary_json),
                "evolution_status": v.evolution_status,
                "is_active": v.is_active,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in versions
        ],
    )


@router.get("/quarantine", response_model=ApiResponse[List[Dict[str, Any]]])
def list_quarantine(
    status_filter: Optional[str] = None,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    meta = MetadataRepository()
    batches = meta.list_quarantine_batches(db, auth.tenant_id, status=status_filter)
    return ApiResponse(
        message="Dead Letter Queue quarantine batches retrieved.",
        data=[
            {
                "id": b.id,
                "run_id": b.run_id,
                "source_table": b.source_table,
                "row_count": b.row_count,
                "reason_summary": json.loads(b.reason_summary_json or "{}"),
                "sample_rows": json.loads(b.sample_rows_json or "[]"),
                "status": b.status,
                "resolution_note": b.resolution_note,
                "created_at": b.created_at.isoformat() if b.created_at else None,
                "resolved_at": b.resolved_at.isoformat() if b.resolved_at else None,
            }
            for b in batches
        ],
    )


@router.post("/quarantine/{batch_id}/resolve", response_model=ApiResponse[Dict[str, Any]])
def resolve_quarantine_batch(
    batch_id: str,
    payload: QuarantineActionRequest,
    auth: AuthContext = Depends(require_permission(Permission.RESOLVE_QUARANTINE)),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    meta = MetadataRepository()
    ledger = AuditLedgerRepository()
    batch = meta.get_quarantine_batch(db, auth.tenant_id, batch_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quarantine batch not found.")
    if batch.status != "OPEN":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Quarantine batch is already resolved ({batch.status}).",
        )

    prev_status = batch.status
    new_status = "DISCARDED" if payload.action == "approve_discard" else "REPROCESSED"
    batch.status = new_status
    batch.resolution_note = payload.resolution_note
    batch.resolved_by_user_id = auth.user_id
    batch.resolved_at = datetime.now(timezone.utc)

    ledger.append_entry(
        db,
        tenant_id=auth.tenant_id,
        actor_user_id=auth.user_id,
        event_type="QUARANTINE_BATCH_RESOLVED",
        entity_type="quarantine_batch",
        entity_id=batch.id,
        previous_state={"status": prev_status},
        new_state={
            "status": new_status,
            "action": payload.action,
            "resolution_note": payload.resolution_note,
        },
    )
    db.commit()

    return ApiResponse(
        message=f"Quarantine batch marked as {new_status}.",
        data={
            "id": batch.id,
            "status": batch.status,
            "resolution_note": batch.resolution_note,
            "resolved_at": batch.resolved_at.isoformat() if batch.resolved_at else None,
        },
    )
