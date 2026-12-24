from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import AuthContext, get_current_auth
from app.domain.dag_definitions import DAG_ASSET_MAP
from app.domain.schemas import ApiResponse
from app.services.lineage_service import LineageService
from app.services.transform_service import TransformationService

router = APIRouter(prefix="/lineage", tags=["Column-Level AST Lineage"])


@router.get("/graph", response_model=ApiResponse[Dict[str, Any]])
def get_lineage_graph(
    _auth: AuthContext = Depends(get_current_auth),
) -> ApiResponse[Dict[str, Any]]:
    svc = LineageService()
    return ApiResponse(
        message="AST-derived table and column-level lineage graph generated.",
        data=svc.build_full_lineage_graph(),
    )


@router.get("/impact", response_model=ApiResponse[Dict[str, Any]])
def get_impact_analysis(
    target_id: str = Query(..., min_length=3, description="Table ID (silver.stg_orders) or Column ID (bronze.orders.gross_amount)"),
    _auth: AuthContext = Depends(get_current_auth),
) -> ApiResponse[Dict[str, Any]]:
    svc = LineageService()
    return ApiResponse(
        message=f"Blast-radius impact analysis completed for '{target_id}'.",
        data=svc.analyze_impact(target_id),
    )


@router.get("/sql/{asset_id}", response_model=ApiResponse[Dict[str, Any]])
def get_model_sql(
    asset_id: str,
    _auth: AuthContext = Depends(get_current_auth),
) -> ApiResponse[Dict[str, Any]]:
    node = DAG_ASSET_MAP.get(asset_id)
    if node is None or not node.sql_file:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No SQL transformation model associated with '{asset_id}'.",
        )
    tsvc = TransformationService()
    return ApiResponse(
        message="SQL transformation model source retrieved.",
        data={
            "asset_id": asset_id,
            "sql_file": node.sql_file,
            "sql": tsvc.get_model_sql(node.sql_file),
        },
    )
