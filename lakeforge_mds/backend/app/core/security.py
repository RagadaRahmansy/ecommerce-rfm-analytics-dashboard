from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, Set

import bcrypt
import jwt

from app.core.config import get_settings


class UserRole(str, Enum):
    ADMIN = "admin"
    DATA_ENGINEER = "data_engineer"
    ANALYTICS_ENGINEER = "analytics_engineer"
    VIEWER = "viewer"


class Permission(str, Enum):
    TRIGGER_PIPELINE = "trigger_pipeline"
    INJECT_CHAOS = "inject_chaos"
    RESOLVE_QUARANTINE = "resolve_quarantine"
    EDIT_GOVERNANCE = "edit_governance"
    RUN_SQL_WORKBENCH = "run_sql_workbench"
    VIEW_UNMASKED_PII = "view_unmasked_pii"
    QUERY_ALL_LAYERS = "query_all_layers"


ROLE_PERMISSIONS: Dict[UserRole, Set[Permission]] = {
    UserRole.ADMIN: {
        Permission.TRIGGER_PIPELINE,
        Permission.INJECT_CHAOS,
        Permission.RESOLVE_QUARANTINE,
        Permission.EDIT_GOVERNANCE,
        Permission.RUN_SQL_WORKBENCH,
        Permission.VIEW_UNMASKED_PII,
        Permission.QUERY_ALL_LAYERS,
    },
    UserRole.DATA_ENGINEER: {
        Permission.TRIGGER_PIPELINE,
        Permission.INJECT_CHAOS,
        Permission.RESOLVE_QUARANTINE,
        Permission.EDIT_GOVERNANCE,
        Permission.RUN_SQL_WORKBENCH,
        Permission.QUERY_ALL_LAYERS,
    },
    UserRole.ANALYTICS_ENGINEER: {
        Permission.TRIGGER_PIPELINE,
        Permission.EDIT_GOVERNANCE,
        Permission.RUN_SQL_WORKBENCH,
        Permission.QUERY_ALL_LAYERS,
    },
    UserRole.VIEWER: {
        Permission.RUN_SQL_WORKBENCH,
    },
}


def hash_password(plain_password: str, rounds: int = 12) -> str:
    """Hash password with bcrypt (cost >= 12 per STANDARDS.md)."""
    salt = bcrypt.gensalt(rounds=rounds)
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Constant-time bcrypt password verification."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except ValueError:
        return False


def create_access_token(
    *,
    subject: str,
    tenant_id: str,
    role: str,
    email: str,
    expires_minutes: int | None = None,
) -> str:
    """Create a signed HS256 JWT without sensitive credentials in payload."""
    settings = get_settings()
    expire_delta = timedelta(
        minutes=expires_minutes if expires_minutes is not None else settings.jwt_expire_minutes
    )
    now = datetime.now(timezone.utc)
    payload: Dict[str, Any] = {
        "sub": subject,
        "tenant_id": tenant_id,
        "role": role,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + expire_delta).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> Dict[str, Any]:
    """Decode and validate JWT signature and expiration."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )


def has_permission(role: str, permission: Permission) -> bool:
    try:
        enum_role = UserRole(role)
    except ValueError:
        return False
    return permission in ROLE_PERMISSIONS.get(enum_role, set())
