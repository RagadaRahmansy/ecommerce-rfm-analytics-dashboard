from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.domain.dag_definitions import DAG_ASSETS
from app.models.metadata_models import (
    CatalogAsset,
    IngestionWatermark,
    PipelineRun,
    PipelineTaskRun,
    QualityCheckResult,
    QuarantineBatch,
    SchemaRegistryVersion,
    Tenant,
    User,
)


class MetadataRepository:
    """Tenant-scoped metadata and governance persistence layer."""

    # ── Tenants & Users ──
    def get_tenant_by_slug(self, db: Session, slug: str) -> Optional[Tenant]:
        return db.execute(select(Tenant).where(Tenant.slug == slug)).scalar_one_or_none()

    def get_tenant_by_id(self, db: Session, tenant_id: str) -> Optional[Tenant]:
        return db.execute(select(Tenant).where(Tenant.id == tenant_id)).scalar_one_or_none()

    def get_user_by_email(self, db: Session, email: str) -> Optional[User]:
        return db.execute(
            select(User).where(User.email == email, User.deleted_at.is_(None))
        ).scalar_one_or_none()

    def get_user_by_id(self, db: Session, user_id: str, tenant_id: str) -> Optional[User]:
        return db.execute(
            select(User).where(
                User.id == user_id,
                User.tenant_id == tenant_id,
                User.deleted_at.is_(None),
            )
        ).scalar_one_or_none()

    # ── Watermarks ──
    def get_watermark(self, db: Session, tenant_id: str, source_table: str) -> Optional[IngestionWatermark]:
        return db.execute(
            select(IngestionWatermark).where(
                IngestionWatermark.tenant_id == tenant_id,
                IngestionWatermark.source_table == source_table,
            )
        ).scalar_one_or_none()

    def list_watermarks(self, db: Session, tenant_id: str) -> List[IngestionWatermark]:
        return list(
            db.execute(
                select(IngestionWatermark)
                .where(IngestionWatermark.tenant_id == tenant_id)
                .order_by(IngestionWatermark.source_table.asc())
            )
            .scalars()
            .all()
        )

    def upsert_watermark(
        self,
        db: Session,
        *,
        tenant_id: str,
        source_table: str,
        watermark_column: str,
        new_watermark_value: str,
        run_id: str,
        rows_added: int,
    ) -> IngestionWatermark:
        wm = self.get_watermark(db, tenant_id, source_table)
        if wm is None:
            wm = IngestionWatermark(
                tenant_id=tenant_id,
                source_table=source_table,
                watermark_column=watermark_column,
                last_watermark_value=new_watermark_value,
                last_run_id=run_id,
                total_rows_ingested=rows_added,
            )
            db.add(wm)
        else:
            wm.last_watermark_value = new_watermark_value
            wm.last_run_id = run_id
            wm.total_rows_ingested += rows_added
            wm.updated_at = datetime.now(timezone.utc)
        db.flush()
        return wm

    # ── Schema Registry ──
    def get_active_schema(
        self, db: Session, tenant_id: str, dataset_name: str
    ) -> Optional[SchemaRegistryVersion]:
        return db.execute(
            select(SchemaRegistryVersion)
            .where(
                SchemaRegistryVersion.tenant_id == tenant_id,
                SchemaRegistryVersion.dataset_name == dataset_name,
                SchemaRegistryVersion.is_active.is_(True),
            )
            .order_by(desc(SchemaRegistryVersion.version))
            .limit(1)
        ).scalar_one_or_none()

    def list_schema_versions(
        self, db: Session, tenant_id: str, dataset_name: Optional[str] = None
    ) -> List[SchemaRegistryVersion]:
        stmt = select(SchemaRegistryVersion).where(SchemaRegistryVersion.tenant_id == tenant_id)
        if dataset_name:
            stmt = stmt.where(SchemaRegistryVersion.dataset_name == dataset_name)
        stmt = stmt.order_by(SchemaRegistryVersion.dataset_name.asc(), desc(SchemaRegistryVersion.version))
        return list(db.execute(stmt).scalars().all())

    def register_schema_version(
        self,
        db: Session,
        *,
        tenant_id: str,
        dataset_name: str,
        schema_map: Dict[str, str],
        diff_summary: Dict[str, Any],
        evolution_status: str,
    ) -> SchemaRegistryVersion:
        active = self.get_active_schema(db, tenant_id, dataset_name)
        next_version = 1
        if active is not None:
            active.is_active = False
            next_version = active.version + 1
        record = SchemaRegistryVersion(
            tenant_id=tenant_id,
            dataset_name=dataset_name,
            version=next_version,
            schema_json=json.dumps(schema_map, sort_keys=True),
            diff_summary_json=json.dumps(diff_summary, sort_keys=True),
            evolution_status=evolution_status,
            is_active=True,
        )
        db.add(record)
        db.flush()
        return record

    # ── Pipeline Runs & Tasks ──
    def list_pipeline_runs(self, db: Session, tenant_id: str, limit: int = 30) -> List[PipelineRun]:
        return list(
            db.execute(
                select(PipelineRun)
                .where(PipelineRun.tenant_id == tenant_id)
                .order_by(desc(PipelineRun.started_at))
                .limit(limit)
            )
            .scalars()
            .all()
        )

    def get_pipeline_run(self, db: Session, tenant_id: str, run_id: str) -> Optional[PipelineRun]:
        return db.execute(
            select(PipelineRun).where(
                PipelineRun.tenant_id == tenant_id,
                PipelineRun.id == run_id,
            )
        ).scalar_one_or_none()

    def list_task_runs(self, db: Session, tenant_id: str, run_id: str) -> List[PipelineTaskRun]:
        return list(
            db.execute(
                select(PipelineTaskRun)
                .where(
                    PipelineTaskRun.tenant_id == tenant_id,
                    PipelineTaskRun.run_id == run_id,
                )
                .order_by(PipelineTaskRun.started_at.asc())
            )
            .scalars()
            .all()
        )

    # ── Quality Results & Quarantine ──
    def list_quality_results(
        self, db: Session, tenant_id: str, run_id: Optional[str] = None, limit: int = 100
    ) -> List[QualityCheckResult]:
        stmt = select(QualityCheckResult).where(QualityCheckResult.tenant_id == tenant_id)
        if run_id:
            stmt = stmt.where(QualityCheckResult.run_id == run_id)
        stmt = stmt.order_by(desc(QualityCheckResult.evaluated_at)).limit(limit)
        return list(db.execute(stmt).scalars().all())

    def list_historical_row_counts(
        self, db: Session, tenant_id: str, asset_id: str, limit: int = 15
    ) -> List[int]:
        rows = (
            db.execute(
                select(PipelineTaskRun.rows_out)
                .where(
                    PipelineTaskRun.tenant_id == tenant_id,
                    PipelineTaskRun.asset_id == asset_id,
                    PipelineTaskRun.status == "SUCCESS",
                )
                .order_by(desc(PipelineTaskRun.started_at))
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [int(r) for r in rows]

    def list_quarantine_batches(
        self, db: Session, tenant_id: str, status: Optional[str] = None
    ) -> List[QuarantineBatch]:
        stmt = select(QuarantineBatch).where(QuarantineBatch.tenant_id == tenant_id)
        if status:
            stmt = stmt.where(QuarantineBatch.status == status)
        stmt = stmt.order_by(desc(QuarantineBatch.created_at))
        return list(db.execute(stmt).scalars().all())

    def get_quarantine_batch(
        self, db: Session, tenant_id: str, batch_id: str
    ) -> Optional[QuarantineBatch]:
        return db.execute(
            select(QuarantineBatch).where(
                QuarantineBatch.tenant_id == tenant_id,
                QuarantineBatch.id == batch_id,
            )
        ).scalar_one_or_none()

    # ── Governance Catalog ──
    def ensure_catalog_seeded(self, db: Session, tenant_id: str) -> None:
        existing_ids = set(
            db.execute(select(CatalogAsset.asset_id).where(CatalogAsset.tenant_id == tenant_id))
            .scalars()
            .all()
        )
        for node in DAG_ASSETS:
            if node.asset_id not in existing_ids:
                db.add(
                    CatalogAsset(
                        tenant_id=tenant_id,
                        asset_id=node.asset_id,
                        layer=node.layer,
                        owner=node.owner,
                        tier=node.tier,
                        sla_seconds=node.sla_seconds,
                        description=node.description,
                        tags_json=json.dumps(node.tags),
                        pii_columns_json=json.dumps(node.pii_columns),
                    )
                )
        db.flush()

    def list_catalog_assets(self, db: Session, tenant_id: str) -> List[CatalogAsset]:
        self.ensure_catalog_seeded(db, tenant_id)
        return list(
            db.execute(
                select(CatalogAsset)
                .where(CatalogAsset.tenant_id == tenant_id)
                .order_by(CatalogAsset.layer.asc(), CatalogAsset.asset_id.asc())
            )
            .scalars()
            .all()
        )

    def get_catalog_asset(self, db: Session, tenant_id: str, asset_id: str) -> Optional[CatalogAsset]:
        self.ensure_catalog_seeded(db, tenant_id)
        return db.execute(
            select(CatalogAsset).where(
                CatalogAsset.tenant_id == tenant_id,
                CatalogAsset.asset_id == asset_id,
            )
        ).scalar_one_or_none()
