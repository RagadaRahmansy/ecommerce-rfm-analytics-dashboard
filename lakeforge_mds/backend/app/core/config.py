from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Application settings loaded from environment variables or local .env."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_prefix="LAKEFORGE_",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "LakeForge MDS Lakehouse"
    app_version: str = "1.0.0"
    env: str = "development"
    log_level: str = "INFO"

    jwt_secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480

    metadata_db_url: str = Field(
        default_factory=lambda: f"sqlite:///{(PROJECT_ROOT / 'lakeforge_metadata.db').as_posix()}"
    )
    data_lake_root: str = Field(
        default_factory=lambda: str(PROJECT_ROOT / "data_lake")
    )

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    workbench_max_rows: int = 500
    workbench_timeout_seconds: int = 10

    github_token: str | None = None
    github_default_repos: str = "duckdb/duckdb,pola-rs/polars"

    @property
    def github_default_repo_list(self) -> List[str]:
        return [r.strip() for r in self.github_default_repos.split(",") if r.strip()]

    @property
    def cors_origin_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def data_lake_path(self) -> Path:
        path = Path(self.data_lake_root)
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
