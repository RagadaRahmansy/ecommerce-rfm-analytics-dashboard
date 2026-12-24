from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth
from app.domain.schemas import ApiResponse, LoginRequest, TokenResponse, UserProfile
from app.repositories.db import get_db
from app.repositories.metadata_repo import MetadataRepository
from app.services.auth_service import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication & RBAC"])


@router.post("/login", response_model=ApiResponse[TokenResponse])
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> ApiResponse[TokenResponse]:
    auth_service = AuthService()
    token_resp = auth_service.authenticate_user(db, payload.email, payload.password)
    if token_resp is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    return ApiResponse(message="Authentication successful.", data=token_resp)


@router.get("/me", response_model=ApiResponse[UserProfile])
def get_me(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[UserProfile]:
    meta_repo = MetadataRepository()
    auth_service = AuthService()
    user = meta_repo.get_user_by_id(db, auth.user_id, auth.tenant_id)
    tenant = meta_repo.get_tenant_by_id(db, auth.tenant_id)
    assert user is not None and tenant is not None
    return ApiResponse(
        message="Active profile retrieved.",
        data=auth_service.build_user_profile(user, tenant),
    )
