from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_permission
from app.core.security import Permission
from app.domain.schemas import ApiResponse, UpdateCatalogGovernanceRequest
from app.repositories.db import get_db
from app.services.catalog_service import CatalogAndWorkbenchService

router = APIRouter(prefix="/catalog", tags=["Governance Catalog"])


@router.get("/assets", response_model=ApiResponse[List[Dict[str, Any]]])
def list_catalog_assets(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    svc = CatalogAndWorkbenchService()
    return ApiResponse(
        message="Governance catalog loaded.",
        data=svc.list_catalog(db, auth.tenant_id),
    )


@router.get("/assets/{asset_id}/profile", response_model=ApiResponse[Dict[str, Any]])
def profile_catalog_asset(
    asset_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    svc = CatalogAndWorkbenchService()
    try:
        profile = svc.profile_asset(
            db, tenant_id=auth.tenant_id, asset_id=asset_id, user_role=auth.role
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return ApiResponse(message=f"Live column profile computed for {asset_id}.", data=profile)


@router.patch("/assets/{asset_id}", response_model=ApiResponse[Dict[str, Any]])
def update_catalog_governance(
    asset_id: str,
    payload: UpdateCatalogGovernanceRequest,
    auth: AuthContext = Depends(require_permission(Permission.EDIT_GOVERNANCE)),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    svc = CatalogAndWorkbenchService()
    try:
        updated = svc.update_governance(
            db,
            tenant_id=auth.tenant_id,
            actor_user_id=auth.user_id,
            asset_id=asset_id,
            payload=payload,
        )
        db.commit()
    except KeyError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return ApiResponse(message="Governance metadata updated and recorded in audit ledger.", data=updated)
