from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1 import auth, catalog, ledger, lineage, pipelines, quality, workbench
from app.core.config import get_settings
from app.core.logging import logger
from app.domain.schemas import (
    ApiErrorItem,
    ApiErrorResponse,
    ApiResponse,
    ChaosProfile,
    SchemaEvolutionPolicy,
    TriggerMode,
    TriggerPipelineRequest,
)
from app.repositories.db import create_all_tables, db_transaction
from app.repositories.metadata_repo import MetadataRepository
from app.services.auth_service import AuthService
from app.services.orchestrator_service import DagOrchestratorService


def bootstrap_platform(seed_initial_run: bool = True) -> None:
    """Initialize metadata tables, seed multi-tenant RBAC principals, and optionally run an initial clean batch."""
    create_all_tables()
    with db_transaction() as db:
        auth_svc = AuthService()
        tenant_ids = auth_svc.seed_default_tenants_and_users(db)

        if seed_initial_run:
            meta = MetadataRepository()
            alpha_id = tenant_ids["tenant_alpha"]
            existing_runs = meta.list_pipeline_runs(db, alpha_id, limit=1)
            if not existing_runs:
                logger.info("Bootstrapping initial Medallion Lakehouse snapshot for tenant_alpha...")
                orch = DagOrchestratorService()
                orch.execute_pipeline(
                    db,
                    tenant_id=alpha_id,
                    actor_user_id=None,
                    request=TriggerPipelineRequest(
                        trigger_mode=TriggerMode.INCREMENTAL,
                        chaos_profile=ChaosProfile.CLEAN,
                        schema_policy=SchemaEvolutionPolicy.ADDITIVE_EVOLVE,
                        batch_size=140,
                    ),
                    seed=202601,
                )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bootstrap_platform(seed_initial_run=True)
    yield


def create_app(run_lifespan: bool = True) -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="End-to-End Modern Data Stack Lakehouse: Incremental ELT, DAG Orchestrator, Automated Data Quality Gates, Column-Level AST Lineage & Governance Catalog.",
        lifespan=lifespan if run_lifespan else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        body = ApiErrorResponse(
            message=str(exc.detail),
            errors=[ApiErrorItem(detail=str(exc.detail))],
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        items = [
            ApiErrorItem(
                field=".".join(str(loc) for loc in err.get("loc", [])),
                detail=err.get("msg", "Invalid input"),
            )
            for err in exc.errors()
        ]
        body = ApiErrorResponse(message="Request input validation failed.", errors=items)
        return JSONResponse(status_code=422, content=body.model_dump())

    @app.exception_handler(Exception)
    async def generic_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled internal server error: %s", exc, exc_info=True)
        body = ApiErrorResponse(
            message="An internal processing error occurred. Please check server logs.",
            errors=[ApiErrorItem(detail="Internal server error")],
        )
        return JSONResponse(status_code=500, content=body.model_dump())

    @app.get("/health", response_model=ApiResponse[dict])
    def health_check() -> ApiResponse[dict]:
        return ApiResponse(
            message="LakeForge Control Plane healthy.",
            data={"status": "ok", "version": settings.app_version, "env": settings.env},
        )

    prefix = "/api/v1"
    app.include_router(auth.router, prefix=prefix)
    app.include_router(pipelines.router, prefix=prefix)
    app.include_router(quality.router, prefix=prefix)
    app.include_router(lineage.router, prefix=prefix)
    app.include_router(catalog.router, prefix=prefix)
    app.include_router(workbench.router, prefix=prefix)
    app.include_router(ledger.router, prefix=prefix)

    return app


app = create_app(run_lifespan=True)
