from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import (
    ROLE_PERMISSIONS,
    UserRole,
    create_access_token,
    hash_password,
    verify_password,
)
from app.domain.schemas import TokenResponse, UserProfile
from app.models.metadata_models import Tenant, User
from app.repositories.ledger_repo import AuditLedgerRepository
from app.repositories.metadata_repo import MetadataRepository


class AuthService:
    """Authentication, tenant bootstrap, and RBAC profile resolution."""

    def __init__(self) -> None:
        self.meta_repo = MetadataRepository()
        self.ledger_repo = AuditLedgerRepository()

    def build_user_profile(self, user: User, tenant: Tenant) -> UserProfile:
        perms = sorted(p.value for p in ROLE_PERMISSIONS.get(UserRole(user.role), set()))
        return UserProfile(
            id=user.id,
            tenant_id=user.tenant_id,
            tenant_slug=tenant.slug,
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            permissions=perms,
        )

    def authenticate_user(self, db: Session, email: str, password: str) -> Optional[TokenResponse]:
        user = self.meta_repo.get_user_by_email(db, email.strip().lower())
        if user is None or not user.is_active:
            return None
        if not verify_password(password, user.password_hash):
            return None
        tenant = self.meta_repo.get_tenant_by_id(db, user.tenant_id)
        if tenant is None or not tenant.is_active:
            return None

        token = create_access_token(
            subject=user.id,
            tenant_id=user.tenant_id,
            role=user.role,
            email=user.email,
        )
        return TokenResponse(access_token=token, user=self.build_user_profile(user, tenant))

    def seed_default_tenants_and_users(self, db: Session) -> dict[str, str]:
        """Idempotently seed two isolated tenants and RBAC demo users."""
        tenants_spec = [
            ("tenant_alpha", "Alpha Commerce Corp"),
            ("tenant_beta", "Beta Logistics Retail"),
        ]
        tenant_ids: dict[str, str] = {}
        for slug, name in tenants_spec:
            t = self.meta_repo.get_tenant_by_slug(db, slug)
            if t is None:
                t = Tenant(slug=slug, name=name, is_active=True)
                db.add(t)
                db.flush()
                self.meta_repo.ensure_catalog_seeded(db, t.id)
                self.ledger_repo.append_entry(
                    db,
                    tenant_id=t.id,
                    actor_user_id=None,
                    event_type="TENANT_PROVISIONED",
                    entity_type="tenant",
                    entity_id=t.id,
                    new_state={"slug": slug, "name": name},
                )
            tenant_ids[slug] = t.id

        if get_settings().env == "production":
            return tenant_ids  # Never seed demo credentials in production

        # Bcrypt cost 12 demo credentials for local workstation testing
        users_spec = [
            ("tenant_alpha", "admin@alpha.lakeforge.io", "Ragada Admin", UserRole.ADMIN.value, "LakeForgeAdmin#2026"),
            ("tenant_alpha", "de@alpha.lakeforge.io", "Nadia DataEng", UserRole.DATA_ENGINEER.value, "LakeForgeDE#2026"),
            ("tenant_alpha", "ae@alpha.lakeforge.io", "Budi AnalyticsEng", UserRole.ANALYTICS_ENGINEER.value, "LakeForgeAE#2026"),
            ("tenant_alpha", "viewer@alpha.lakeforge.io", "Siti ExecViewer", UserRole.VIEWER.value, "LakeForgeViewer#2026"),
            ("tenant_beta", "admin@beta.lakeforge.io", "Beta Tenant Admin", UserRole.ADMIN.value, "BetaAdmin#2026"),
        ]
        for slug, email, full_name, role, raw_pw in users_spec:
            existing = self.meta_repo.get_user_by_email(db, email)
            if existing is None:
                user = User(
                    tenant_id=tenant_ids[slug],
                    email=email,
                    full_name=full_name,
                    role=role,
                    password_hash=hash_password(raw_pw, rounds=12),
                    is_active=True,
                )
                db.add(user)
                db.flush()
        return tenant_ids
