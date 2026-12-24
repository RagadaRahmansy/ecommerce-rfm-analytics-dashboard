from __future__ import annotations

import json
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.core.logging import logger
from app.domain.dag_definitions import DAG_ASSETS, DAG_ASSET_MAP, DagAssetNode
from app.domain.schemas import (
    ChaosProfile,
    SchemaEvolutionPolicy,
    SyncGitHubRequest,
    TriggerMode,
    TriggerPipelineRequest,
)
from app.models.metadata_models import PipelineRun, PipelineTaskRun
from app.repositories.lakehouse_repo import LakehouseRepository
from app.repositories.ledger_repo import AuditLedgerRepository
from app.repositories.metadata_repo import MetadataRepository
from app.services.chaos_service import ChaosDataGeneratorService
from app.services.github_extractor_service import GitHubRestExtractorService
from app.services.ingestion_service import IngestionService
from app.services.quality_service import DataQualityService
from app.services.transform_service import TransformationService


class DagOrchestratorService:
    """Topological DAG orchestrator with retries, SLA monitoring, and Quality Gate circuit breaker."""

    def __init__(self, lakehouse: Optional[LakehouseRepository] = None) -> None:
        self.lakehouse = lakehouse or LakehouseRepository()
        self.meta_repo = MetadataRepository()
        self.ledger_repo = AuditLedgerRepository()
        self.chaos_service = ChaosDataGeneratorService()
        self.ingestion_service = IngestionService(self.lakehouse)
        self.transform_service = TransformationService(self.lakehouse)
        self.quality_service = DataQualityService(self.lakehouse)

    @staticmethod
    def topological_sort(nodes: List[DagAssetNode]) -> List[DagAssetNode]:
        """Kahn's algorithm topological ordering with cycle detection."""
        node_map = {n.asset_id: n for n in nodes}
        in_degree: Dict[str, int] = {n.asset_id: 0 for n in nodes}
        downstream: Dict[str, List[str]] = {n.asset_id: [] for n in nodes}

        for node in nodes:
            for up in node.upstream:
                if up in node_map:
                    in_degree[node.asset_id] += 1
                    downstream[up].append(node.asset_id)

        queue = deque([nid for nid, deg in in_degree.items() if deg == 0])
        ordered: List[DagAssetNode] = []

        while queue:
            curr = queue.popleft()
            ordered.append(node_map[curr])
            for nxt in downstream[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if len(ordered) != len(nodes):
            raise RuntimeError("Cycle detected in Medallion DAG definition.")
        return ordered

    def get_dag_blueprint(self) -> Dict[str, Any]:
        ordered = self.topological_sort(DAG_ASSETS)
        nodes = [
            {
                "asset_id": n.asset_id,
                "layer": n.layer,
                "upstream": n.upstream,
                "owner": n.owner,
                "tier": n.tier,
                "sla_seconds": n.sla_seconds,
                "description": n.description,
                "tags": n.tags,
                "sql_file": n.sql_file,
                "pii_columns": n.pii_columns,
            }
            for n in ordered
        ]
        edges = [
            {"source": up, "target": n.asset_id}
            for n in ordered
            for up in n.upstream
        ]
        return {"nodes": nodes, "edges": edges}

    def execute_pipeline(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: Optional[str],
        request: TriggerPipelineRequest,
        seed: Optional[int] = None,
    ) -> PipelineRun:
        run_start = time.perf_counter()
        self.meta_repo.ensure_catalog_seeded(db, tenant_id)

        run = PipelineRun(
            tenant_id=tenant_id,
            triggered_by_user_id=actor_user_id,
            trigger_mode=request.trigger_mode.value,
            chaos_profile=request.chaos_profile.value,
            schema_policy=request.schema_policy.value,
            status="RUNNING",
            quality_gate_passed=True,
        )
        db.add(run)
        db.flush()

        self.ledger_repo.append_entry(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="PIPELINE_RUN_STARTED",
            entity_type="pipeline_run",
            entity_id=run.id,
            new_state={
                "trigger_mode": request.trigger_mode.value,
                "chaos_profile": request.chaos_profile.value,
                "schema_policy": request.schema_policy.value,
                "batch_size": request.batch_size,
            },
        )

        # Generate source payloads for Bronze ingestion
        source_batches = self.chaos_service.generate_batch(
            tenant_id=tenant_id,
            chaos_profile=request.chaos_profile,
            batch_size=request.batch_size,
            backfill_start_date=request.backfill_start_date,
            backfill_end_date=request.backfill_end_date,
            seed=seed,
        )

        ordered_nodes = self.topological_sort([n for n in DAG_ASSETS if n.domain == "commerce"])
        task_statuses: Dict[str, str] = {}
        total_ingested = 0
        total_quarantined = 0
        quality_gate_passed = True
        gate_summary: Dict[str, Any] = {}
        full_refresh = request.trigger_mode == TriggerMode.FULL_REFRESH

        for node in ordered_nodes:
            # Skip layers not requested (quality_gate runs whenever silver or gold runs)
            if node.layer in ("bronze", "silver", "gold") and node.layer not in request.target_layers:
                task_statuses[node.asset_id] = "SKIPPED"
                db.add(
                    PipelineTaskRun(
                        tenant_id=tenant_id,
                        run_id=run.id,
                        asset_id=node.asset_id,
                        layer=node.layer,
                        status="SKIPPED",
                        message="Layer excluded by trigger_layers filter.",
                        finished_at=datetime.now(timezone.utc),
                    )
                )
                continue

            # Upstream dependency check (Circuit Breaker!)
            failed_upstreams = [
                up for up in node.upstream
                if task_statuses.get(up) in ("FAILED", "BLOCKED_BY_QUALITY_GATE", "UPSTREAM_FAILED")
            ]
            if failed_upstreams:
                block_status = (
                    "BLOCKED_BY_QUALITY_GATE"
                    if not quality_gate_passed
                    else "UPSTREAM_FAILED"
                )
                task_statuses[node.asset_id] = block_status
                db.add(
                    PipelineTaskRun(
                        tenant_id=tenant_id,
                        run_id=run.id,
                        asset_id=node.asset_id,
                        layer=node.layer,
                        status=block_status,
                        message=f"Halted by circuit breaker due to upstream: {', '.join(failed_upstreams)}",
                        finished_at=datetime.now(timezone.utc),
                    )
                )
                continue

            task_start = time.perf_counter()
            started_dt = datetime.now(timezone.utc)
            attempts = 0
            max_attempts = 2
            last_error: Optional[str] = None
            task_status = "SUCCESS"
            rows_in = 0
            rows_out = 0
            rows_q = 0
            msg = ""

            while attempts < max_attempts:
                attempts += 1
                try:
                    if node.layer == "bronze":
                        source_table = node.asset_id.split(".", 1)[1]
                        records = source_batches.get(source_table, [])
                        rows_in = len(records)
                        outcome = self.ingestion_service.ingest_source_batch(
                            db,
                            tenant_id=tenant_id,
                            actor_user_id=actor_user_id,
                            run_id=run.id,
                            source_table=source_table,
                            records=records,
                            schema_policy=request.schema_policy,
                            full_refresh=full_refresh,
                        )
                        rows_out = outcome.rows_ingested
                        rows_q = outcome.rows_quarantined
                        total_ingested += outcome.rows_ingested
                        total_quarantined += outcome.rows_quarantined
                        msg = outcome.message

                        # Update catalog stats for Bronze
                        stats = self.lakehouse.table_stats(tenant_id, "bronze", source_table)
                        cat = self.meta_repo.get_catalog_asset(db, tenant_id, node.asset_id)
                        if cat is not None:
                            cat.last_row_count = stats["row_count"]
                            cat.last_size_bytes = stats["size_bytes"]
                            cat.last_refreshed_at = datetime.now(timezone.utc)

                        # If breaking drift quarantined the entire batch AND no prior bronze exists, fail task
                        if outcome.rows_ingested == 0 and outcome.rows_quarantined > 0 and not stats["exists"]:
                            task_status = "FAILED"
                            break

                    elif node.layer in ("silver", "gold"):
                        assert node.sql_file is not None
                        t_out = self.transform_service.run_sql_model(
                            tenant_id=tenant_id,
                            asset_id=node.asset_id,
                            sql_rel_path=node.sql_file,
                        )
                        rows_out = t_out.row_count
                        rows_in = t_out.row_count
                        msg = f"Materialized {node.asset_id} ({t_out.row_count} rows, {t_out.size_bytes:,} bytes)"
                        cat = self.meta_repo.get_catalog_asset(db, tenant_id, node.asset_id)
                        if cat is not None:
                            cat.last_row_count = t_out.row_count
                            cat.last_size_bytes = t_out.size_bytes
                            cat.last_refreshed_at = datetime.now(timezone.utc)

                    elif node.layer == "quality_gate":
                        report = self.quality_service.evaluate_silver_gate(
                            db, tenant_id=tenant_id, run_id=run.id
                        )
                        quality_gate_passed = report.passed
                        gate_summary = {
                            "passed": report.passed,
                            "total_checks": report.total_checks,
                            "critical_failures": report.critical_failures,
                            "warnings": report.warnings,
                        }
                        rows_in = report.total_checks
                        rows_out = report.total_checks - report.critical_failures
                        if not report.passed:
                            task_status = "FAILED"
                            msg = (
                                f"CIRCUIT BREAKER TRIPPED: {report.critical_failures} CRITICAL quality failure(s) "
                                f"out of {report.total_checks} checks. Downstream Gold models blocked."
                            )
                            self.ledger_repo.append_entry(
                                db,
                                tenant_id=tenant_id,
                                actor_user_id=actor_user_id,
                                event_type="QUALITY_GATE_CIRCUIT_BREAKER_TRIPPED",
                                entity_type="pipeline_run",
                                entity_id=run.id,
                                new_state=gate_summary,
                            )
                        else:
                            msg = (
                                f"Quality Gate PASSED ({report.total_checks} checks, {report.warnings} warnings)."
                            )
                    last_error = None
                    break
                except Exception as exc:
                    last_error = str(exc)
                    logger.warning(
                        "Task %s attempt %s/%s failed: %s", node.asset_id, attempts, max_attempts, exc
                    )
                    if attempts >= max_attempts:
                        task_status = "FAILED"
                        msg = f"Task failed after {attempts} attempts: {last_error}"

            duration_ms = round((time.perf_counter() - task_start) * 1000.0, 2)
            sla_breached = (duration_ms / 1000.0) > node.sla_seconds
            task_statuses[node.asset_id] = task_status

            db.add(
                PipelineTaskRun(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    asset_id=node.asset_id,
                    layer=node.layer,
                    status=task_status,
                    attempts=attempts,
                    rows_in=rows_in,
                    rows_out=rows_out,
                    rows_quarantined=rows_q,
                    duration_ms=duration_ms,
                    sla_breached=sla_breached,
                    message=msg,
                    started_at=started_dt,
                    finished_at=datetime.now(timezone.utc),
                )
            )

        # Finalize run status
        if not quality_gate_passed:
            final_status = "BLOCKED_BY_QUALITY_GATE"
        elif any(s == "FAILED" for s in task_statuses.values()):
            final_status = "PARTIAL_FAILURE"
        else:
            final_status = "SUCCESS"

        total_ms = round((time.perf_counter() - run_start) * 1000.0, 2)
        run.status = final_status
        run.quality_gate_passed = quality_gate_passed
        run.total_rows_ingested = total_ingested
        run.total_rows_quarantined = total_quarantined
        run.duration_ms = total_ms
        run.finished_at = datetime.now(timezone.utc)
        run.summary_json = json.dumps(
            {
                "task_statuses": task_statuses,
                "quality_gate": gate_summary,
                "rows_ingested": total_ingested,
                "rows_quarantined": total_quarantined,
            }
        )
        db.flush()

        self.ledger_repo.append_entry(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="PIPELINE_RUN_COMPLETED",
            entity_type="pipeline_run",
            entity_id=run.id,
            previous_state={"status": "RUNNING"},
            new_state={
                "status": final_status,
                "quality_gate_passed": quality_gate_passed,
                "rows_ingested": total_ingested,
                "rows_quarantined": total_quarantined,
                "duration_ms": total_ms,
            },
        )
        return run

    def execute_github_sync(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: Optional[str],
        request: SyncGitHubRequest,
        extractor: Optional[GitHubRestExtractorService] = None,
    ) -> tuple[PipelineRun, Dict[str, Any]]:
        """Execute end-to-end GitHub REST API -> Bronze -> Silver -> Quality Gate -> Gold DORA pipeline."""
        run_start = time.perf_counter()
        self.meta_repo.ensure_catalog_seeded(db, tenant_id)
        gh_extractor = extractor or GitHubRestExtractorService()

        run = PipelineRun(
            tenant_id=tenant_id,
            triggered_by_user_id=actor_user_id,
            trigger_mode="github_rest_api",
            chaos_profile=f"repos:{','.join(request.repos)}",
            schema_policy=request.schema_policy.value,
            status="RUNNING",
            quality_gate_passed=True,
        )
        db.add(run)
        db.flush()

        self.ledger_repo.append_entry(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="GITHUB_SYNC_STARTED",
            entity_type="pipeline_run",
            entity_id=run.id,
            new_state={
                "repos": request.repos,
                "max_pages": request.max_pages,
                "use_watermark": request.use_watermark,
            },
        )

        pr_wm_row = (
            self.meta_repo.get_watermark(db, tenant_id, "github_pull_requests")
            if request.use_watermark
            else None
        )
        commit_wm_row = (
            self.meta_repo.get_watermark(db, tenant_id, "github_commits")
            if request.use_watermark
            else None
        )

        payloads, telemetry = gh_extractor.extract_repositories(
            repos=request.repos,
            max_pages=request.max_pages,
            per_page=request.per_page,
            pr_watermark=pr_wm_row.last_watermark_value if pr_wm_row else None,
            commit_watermark=commit_wm_row.last_watermark_value if commit_wm_row else None,
        )

        ordered_nodes = self.topological_sort([n for n in DAG_ASSETS if n.domain == "github"])
        task_statuses: Dict[str, str] = {}
        total_ingested = 0
        total_quarantined = 0
        quality_gate_passed = True
        gate_summary: Dict[str, Any] = {}

        for node in ordered_nodes:
            failed_upstreams = [
                up for up in node.upstream
                if task_statuses.get(up) in ("FAILED", "BLOCKED_BY_QUALITY_GATE", "UPSTREAM_FAILED")
            ]
            if failed_upstreams:
                block_status = (
                    "BLOCKED_BY_QUALITY_GATE" if not quality_gate_passed else "UPSTREAM_FAILED"
                )
                task_statuses[node.asset_id] = block_status
                db.add(
                    PipelineTaskRun(
                        tenant_id=tenant_id,
                        run_id=run.id,
                        asset_id=node.asset_id,
                        layer=node.layer,
                        status=block_status,
                        message=f"Blocked by upstream: {', '.join(failed_upstreams)}",
                        finished_at=datetime.now(timezone.utc),
                    )
                )
                continue

            t0 = time.perf_counter()
            started_dt = datetime.now(timezone.utc)
            task_status = "SUCCESS"
            rows_in = 0
            rows_out = 0
            rows_q = 0
            msg = ""

            try:
                if node.layer == "bronze":
                    src = node.asset_id.split(".", 1)[1]
                    recs = payloads.get(src, [])
                    rows_in = len(recs)
                    outcome = self.ingestion_service.ingest_source_batch(
                        db,
                        tenant_id=tenant_id,
                        actor_user_id=actor_user_id,
                        run_id=run.id,
                        source_table=src,
                        records=recs,
                        schema_policy=request.schema_policy,
                        full_refresh=False,
                    )
                    rows_out = outcome.rows_ingested
                    rows_q = outcome.rows_quarantined
                    total_ingested += outcome.rows_ingested
                    total_quarantined += outcome.rows_quarantined
                    msg = outcome.message
                    stats = self.lakehouse.table_stats(tenant_id, "bronze", src)
                    cat = self.meta_repo.get_catalog_asset(db, tenant_id, node.asset_id)
                    if cat is not None:
                        cat.last_row_count = stats["row_count"]
                        cat.last_size_bytes = stats["size_bytes"]
                        cat.last_refreshed_at = datetime.now(timezone.utc)
                    if not stats["exists"]:
                        task_status = "FAILED"
                        msg = f"No Bronze data available for {src} after GitHub extraction."
                elif node.layer in ("silver", "gold"):
                    assert node.sql_file is not None
                    t_out = self.transform_service.run_sql_model(
                        tenant_id=tenant_id,
                        asset_id=node.asset_id,
                        sql_rel_path=node.sql_file,
                    )
                    rows_in = t_out.row_count
                    rows_out = t_out.row_count
                    msg = f"Materialized {node.asset_id} ({t_out.row_count} rows, {t_out.size_bytes:,} bytes)"
                    cat = self.meta_repo.get_catalog_asset(db, tenant_id, node.asset_id)
                    if cat is not None:
                        cat.last_row_count = t_out.row_count
                        cat.last_size_bytes = t_out.size_bytes
                        cat.last_refreshed_at = datetime.now(timezone.utc)
                elif node.layer == "quality_gate":
                    report = self.quality_service.evaluate_github_gate(
                        db, tenant_id=tenant_id, run_id=run.id
                    )
                    quality_gate_passed = report.passed
                    gate_summary = {
                        "passed": report.passed,
                        "total_checks": report.total_checks,
                        "critical_failures": report.critical_failures,
                        "warnings": report.warnings,
                    }
                    rows_in = report.total_checks
                    rows_out = report.total_checks - report.critical_failures
                    if not report.passed:
                        task_status = "FAILED"
                        msg = f"GitHub Quality Gate FAILED ({report.critical_failures} critical)."
                    else:
                        msg = f"GitHub Quality Gate PASSED ({report.total_checks} checks)."
            except Exception as exc:
                task_status = "FAILED"
                msg = f"Task failed: {exc}"
                logger.warning("GitHub DAG task %s failed: %s", node.asset_id, exc)

            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            task_statuses[node.asset_id] = task_status
            db.add(
                PipelineTaskRun(
                    tenant_id=tenant_id,
                    run_id=run.id,
                    asset_id=node.asset_id,
                    layer=node.layer,
                    status=task_status,
                    attempts=1,
                    rows_in=rows_in,
                    rows_out=rows_out,
                    rows_quarantined=rows_q,
                    duration_ms=duration_ms,
                    sla_breached=(duration_ms / 1000.0) > node.sla_seconds,
                    message=msg,
                    started_at=started_dt,
                    finished_at=datetime.now(timezone.utc),
                )
            )

        if not quality_gate_passed:
            final_status = "BLOCKED_BY_QUALITY_GATE"
        elif any(s == "FAILED" for s in task_statuses.values()):
            final_status = "PARTIAL_FAILURE"
        else:
            final_status = "SUCCESS"

        total_ms = round((time.perf_counter() - run_start) * 1000.0, 2)
        telemetry_dict = {
            "repos_synced": telemetry.repos_synced,
            "pages_fetched": telemetry.pages_fetched,
            "not_modified_hits": telemetry.not_modified_hits,
            "retries_performed": telemetry.retries_performed,
            "rate_limit_remaining": telemetry.rate_limit_remaining,
            "pr_rows_extracted": telemetry.pr_rows_extracted,
            "commit_rows_extracted": telemetry.commit_rows_extracted,
        }
        run.status = final_status
        run.quality_gate_passed = quality_gate_passed
        run.total_rows_ingested = total_ingested
        run.total_rows_quarantined = total_quarantined
        run.duration_ms = total_ms
        run.finished_at = datetime.now(timezone.utc)
        run.summary_json = json.dumps(
            {
                "task_statuses": task_statuses,
                "quality_gate": gate_summary,
                "github_telemetry": telemetry_dict,
            }
        )
        db.flush()

        self.ledger_repo.append_entry(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="GITHUB_SYNC_COMPLETED",
            entity_type="pipeline_run",
            entity_id=run.id,
            previous_state={"status": "RUNNING"},
            new_state={
                "status": final_status,
                "repos": request.repos,
                "rows_ingested": total_ingested,
                "rows_quarantined": total_quarantined,
                "pages_fetched": telemetry.pages_fetched,
                "not_modified_hits": telemetry.not_modified_hits,
            },
        )
        return run, telemetry_dict
