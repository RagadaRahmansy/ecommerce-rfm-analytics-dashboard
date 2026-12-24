from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")


class ResponseMeta(BaseModel):
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    )
    version: str = "1.0"


class ApiResponse(BaseModel, Generic[T]):
    success: bool = True
    message: str
    data: T
    meta: ResponseMeta = Field(default_factory=ResponseMeta)


class ApiErrorItem(BaseModel):
    field: Optional[str] = None
    detail: str


class ApiErrorResponse(BaseModel):
    success: bool = False
    message: str
    errors: List[ApiErrorItem] = Field(default_factory=list)


# ── Auth & Identity ───────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)
    password: str = Field(..., min_length=6, max_length=128)


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    tenant_id: str
    tenant_slug: str
    email: str
    full_name: str
    role: str
    permissions: List[str]


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserProfile


# ── Pipeline & Chaos Triggers ─────────────────────────────────────

class ChaosProfile(str, Enum):
    CLEAN = "clean"
    DUPLICATE_STORM = "duplicate_storm"
    LATE_ARRIVING = "late_arriving"
    SCHEMA_DRIFT_ADDITIVE = "schema_drift_additive"
    SCHEMA_DRIFT_BREAKING = "schema_drift_breaking"
    POISON_PILL = "poison_pill"
    MIXED_CHAOS = "mixed_chaos"


class TriggerMode(str, Enum):
    INCREMENTAL = "incremental"
    FULL_REFRESH = "full_refresh"
    BACKFILL = "backfill"


class SchemaEvolutionPolicy(str, Enum):
    STRICT = "strict"
    ADDITIVE_EVOLVE = "additive_evolve"
    QUARANTINE_DRIFT = "quarantine_drift"


class TriggerPipelineRequest(BaseModel):
    trigger_mode: TriggerMode = TriggerMode.INCREMENTAL
    chaos_profile: ChaosProfile = ChaosProfile.CLEAN
    schema_policy: SchemaEvolutionPolicy = SchemaEvolutionPolicy.ADDITIVE_EVOLVE
    batch_size: int = Field(default=120, ge=10, le=5000)
    backfill_start_date: Optional[date] = None
    backfill_end_date: Optional[date] = None
    target_layers: List[str] = Field(default_factory=lambda: ["bronze", "silver", "gold"])

    @field_validator("target_layers")
    @classmethod
    def validate_layers(cls, v: List[str]) -> List[str]:
        allowed = {"bronze", "silver", "gold"}
        invalid = [layer for layer in v if layer not in allowed]
        if invalid:
            raise ValueError(f"Unsupported layer(s): {invalid}. Allowed: {sorted(allowed)}")
        return v


class QuarantineActionRequest(BaseModel):
    action: str = Field(..., pattern="^(approve_discard|reprocess_cleaned)$")
    resolution_note: str = Field(..., min_length=3, max_length=500)


class UpdateCatalogGovernanceRequest(BaseModel):
    owner: Optional[str] = Field(default=None, min_length=2, max_length=120)
    tier: Optional[str] = Field(default=None, pattern="^(TIER_1|TIER_2|TIER_3)$")
    description: Optional[str] = Field(default=None, max_length=1000)
    tags: Optional[List[str]] = None
    sla_seconds: Optional[int] = Field(default=None, ge=5, le=86400)


class SqlWorkbenchRequest(BaseModel):
    sql: str = Field(..., min_length=6, max_length=8000)
    limit: int = Field(default=100, ge=1, le=500)


class SqlWorkbenchResult(BaseModel):
    columns: List[str]
    rows: List[Dict[str, Any]]
    row_count: int
    execution_ms: float
    pii_masked: bool
    accessible_layers: List[str]


# ── GitHub REST API Sync ──────────────────────────────────────────

class SyncGitHubRequest(BaseModel):
    repos: List[str] = Field(default_factory=lambda: ["duckdb/duckdb"], min_length=1, max_length=5)
    max_pages: int = Field(default=2, ge=1, le=5)
    per_page: int = Field(default=30, ge=5, le=100)
    use_watermark: bool = True
    schema_policy: SchemaEvolutionPolicy = SchemaEvolutionPolicy.ADDITIVE_EVOLVE

    @field_validator("repos")
    @classmethod
    def validate_repo_slugs(cls, repos: List[str]) -> List[str]:
        import re

        pattern = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
        cleaned: List[str] = []
        for raw in repos:
            slug = raw.strip()
            if not pattern.match(slug) or ".." in slug:
                raise ValueError(
                    f"Invalid GitHub repository slug '{raw}'. Expected strict 'owner/repo' format."
                )
            cleaned.append(slug)
        return cleaned
