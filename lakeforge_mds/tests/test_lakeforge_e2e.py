from __future__ import annotations

import os
from pathlib import Path
from typing import Dict

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.domain.schemas import (
    ChaosProfile,
    SchemaEvolutionPolicy,
    TriggerMode,
    TriggerPipelineRequest,
)
from app.main import bootstrap_platform, create_app
from app.repositories.db import create_all_tables, db_transaction
from app.repositories.lakehouse_repo import LakehouseRepository
from app.repositories.ledger_repo import AuditLedgerRepository
from app.services.auth_service import AuthService
from app.services.catalog_service import CatalogAndWorkbenchService
from app.services.lineage_service import LineageService
from app.services.orchestrator_service import DagOrchestratorService


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide a completely isolated SQLite metadata DB and Lakehouse directory per test."""
    db_path = tmp_path / "test_meta.db"
    lake_path = tmp_path / "test_lake"
    monkeypatch.setenv("LAKEFORGE_METADATA_DB_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("LAKEFORGE_DATA_LAKE_ROOT", str(lake_path))
    monkeypatch.setenv("LAKEFORGE_JWT_SECRET_KEY", "test-secret-key-at-least-32-bytes-long-12345")
    get_settings.cache_clear()
    create_all_tables(f"sqlite:///{db_path.as_posix()}")
    with db_transaction() as db:
        tenant_ids = AuthService().seed_default_tenants_and_users(db)
    yield {"db_path": db_path, "lake_path": lake_path, "tenant_ids": tenant_ids}
    get_settings.cache_clear()


def _login(client: TestClient, email: str, password: str) -> Dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_end_to_end_clean_medallion_and_idempotency(isolated_env):
    """Running a clean batch materializes Bronze->Silver->Gold; duplicate storm stays idempotent."""
    lake = LakehouseRepository(isolated_env["lake_path"])
    orch = DagOrchestratorService(lake)
    alpha_id = isolated_env["tenant_ids"]["tenant_alpha"]

    with db_transaction() as db:
        run1 = orch.execute_pipeline(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=TriggerPipelineRequest(
                trigger_mode=TriggerMode.INCREMENTAL,
                chaos_profile=ChaosProfile.CLEAN,
                batch_size=80,
            ),
            seed=42,
        )
        assert run1.status == "SUCCESS"
        assert run1.quality_gate_passed is True
        assert run1.total_rows_quarantined == 0

    con = lake.create_duckdb_session(alpha_id, allowed_layers=["silver", "gold"])
    try:
        stg_orders_cnt = con.execute("SELECT COUNT(*) FROM silver.stg_orders").fetchone()[0]
        fact_orders_cnt = con.execute("SELECT COUNT(*) FROM gold.fact_orders").fetchone()[0]
        mart_rev_cnt = con.execute("SELECT COUNT(*) FROM gold.mart_revenue_daily").fetchone()[0]
        ltv_cnt = con.execute("SELECT COUNT(*) FROM gold.mart_customer_ltv_cohorts").fetchone()[0]
        inv_cnt = con.execute("SELECT COUNT(*) FROM gold.fact_inventory_ledger").fetchone()[0]
    finally:
        con.close()

    assert stg_orders_cnt == 80
    assert fact_orders_cnt == 80
    assert mart_rev_cnt > 0
    assert ltv_cnt == 40
    assert inv_cnt > 0

    # Run duplicate storm -> Silver deduplication guarantees 0 duplicate order_ids!
    with db_transaction() as db:
        run2 = orch.execute_pipeline(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=TriggerPipelineRequest(
                trigger_mode=TriggerMode.INCREMENTAL,
                chaos_profile=ChaosProfile.DUPLICATE_STORM,
                batch_size=40,
            ),
            seed=99,
        )
        assert run2.status == "SUCCESS"

    con = lake.create_duckdb_session(alpha_id, allowed_layers=["silver", "gold"])
    try:
        total_orders = con.execute("SELECT COUNT(*) FROM silver.stg_orders").fetchone()[0]
        distinct_orders = con.execute("SELECT COUNT(DISTINCT order_id) FROM silver.stg_orders").fetchone()[0]
        scd2_multi_version = con.execute(
            "SELECT COUNT(*) FROM silver.dim_customers_scd2 WHERE version_num > 1"
        ).fetchone()[0]
        active_customers = con.execute(
            "SELECT COUNT(*) FROM silver.dim_customers_scd2 WHERE is_current = TRUE"
        ).fetchone()[0]
    finally:
        con.close()

    assert total_orders == distinct_orders == 120
    assert active_customers == 40
    assert scd2_multi_version > 0  # Proves SCD Type 2 tracked customer tier/region changes!


def test_poison_pill_dlq_and_quality_gate_circuit_breaker(isolated_env):
    """Poison pills route bad rows to DLQ and orphan FKs trip the Silver Quality Gate, blocking Gold."""
    lake = LakehouseRepository(isolated_env["lake_path"])
    orch = DagOrchestratorService(lake)
    alpha_id = isolated_env["tenant_ids"]["tenant_alpha"]

    with db_transaction() as db:
        run = orch.execute_pipeline(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=TriggerPipelineRequest(
                trigger_mode=TriggerMode.INCREMENTAL,
                chaos_profile=ChaosProfile.POISON_PILL,
                batch_size=50,
            ),
            seed=777,
        )
        assert run.total_rows_quarantined == 3  # null PK + negative gross + invalid currency
        assert run.quality_gate_passed is False
        assert run.status == "BLOCKED_BY_QUALITY_GATE"

    # Gold layer must NOT have been materialized because circuit breaker halted downstream tasks!
    assert lake.table_stats(alpha_id, "gold", "fact_orders")["exists"] is False

    # Verify cryptographic hash-chain integrity of the Append-Only Audit Ledger
    with db_transaction() as db:
        integrity = AuditLedgerRepository().verify_chain_integrity(db, tenant_id=alpha_id)
        assert integrity["is_valid"] is True
        assert integrity["total_entries"] >= 4


def test_schema_evolution_additive_and_breaking(isolated_env):
    """Additive schema drift auto-evolves v1->v2; breaking drift quarantines the whole batch."""
    lake = LakehouseRepository(isolated_env["lake_path"])
    orch = DagOrchestratorService(lake)
    alpha_id = isolated_env["tenant_ids"]["tenant_alpha"]

    with db_transaction() as db:
        run_add = orch.execute_pipeline(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=TriggerPipelineRequest(
                trigger_mode=TriggerMode.INCREMENTAL,
                chaos_profile=ChaosProfile.SCHEMA_DRIFT_ADDITIVE,
                schema_policy=SchemaEvolutionPolicy.ADDITIVE_EVOLVE,
                batch_size=30,
            ),
            seed=101,
        )
        assert run_add.status == "SUCCESS"

        run_brk = orch.execute_pipeline(
            db,
            tenant_id=alpha_id,
            actor_user_id=None,
            request=TriggerPipelineRequest(
                trigger_mode=TriggerMode.INCREMENTAL,
                chaos_profile=ChaosProfile.SCHEMA_DRIFT_BREAKING,
                schema_policy=SchemaEvolutionPolicy.ADDITIVE_EVOLVE,
                batch_size=30,
            ),
            seed=202,
        )
        assert run_brk.total_rows_quarantined == 30


def test_sqlglot_column_level_lineage_and_blast_radius():
    """sqlglot AST parser extracts real multi-hop Bronze -> Silver -> Gold column lineage."""
    svc = LineageService()
    graph = svc.build_full_lineage_graph()

    assert graph["stats"]["total_tables"] >= 16
    assert graph["stats"]["total_column_edges"] >= 40

    impact = svc.analyze_impact("bronze.orders.gross_amount")
    assert impact["target_type"] == "column"
    assert "silver.stg_orders.gross_amount_usd" in impact["downstream"]
    assert "gold.fact_orders.gross_amount_usd" in impact["downstream"]
    assert "gold.mart_revenue_daily" in impact["impacted_gold_marts"]


def test_security_rbac_bola_pii_masking_and_sqli_blocking(isolated_env):
    """End-to-end API security verification: RBAC, Cross-Tenant BOLA isolation, PII masking, SQLi blocking."""
    app = create_app(run_lifespan=False)
    client = TestClient(app)

    admin_alpha = _login(client, "admin@alpha.lakeforge.io", "LakeForgeAdmin#2026")
    viewer_alpha = _login(client, "viewer@alpha.lakeforge.io", "LakeForgeViewer#2026")
    admin_beta = _login(client, "admin@beta.lakeforge.io", "BetaAdmin#2026")

    # 1. RBAC: Viewer cannot trigger pipeline
    forbidden_trigger = client.post(
        "/api/v1/pipelines/trigger",
        headers=viewer_alpha,
        json={"trigger_mode": "incremental", "chaos_profile": "clean", "batch_size": 30},
    )
    assert forbidden_trigger.status_code == 403

    # 2. Admin Alpha runs pipeline
    ok_trigger = client.post(
        "/api/v1/pipelines/trigger",
        headers=admin_alpha,
        json={"trigger_mode": "incremental", "chaos_profile": "clean", "batch_size": 40},
    )
    assert ok_trigger.status_code == 200
    alpha_run_id = ok_trigger.json()["data"]["run"]["id"]

    # 3. BOLA / Multi-Tenant Isolation: Admin Beta MUST NOT see Admin Alpha's run
    bola_resp = client.get(f"/api/v1/pipelines/runs/{alpha_run_id}", headers=admin_beta)
    assert bola_resp.status_code == 404

    # 4. PII Masking: Admin sees unmasked email; Data Engineer sees masked email
    de_alpha = _login(client, "de@alpha.lakeforge.io", "LakeForgeDE#2026")
    prof_admin = client.get("/api/v1/catalog/assets/silver.dim_customers_scd2/profile", headers=admin_alpha)
    prof_de = client.get("/api/v1/catalog/assets/silver.dim_customers_scd2/profile", headers=de_alpha)
    assert prof_admin.json()["data"]["pii_masked"] is False
    assert prof_de.json()["data"]["pii_masked"] is True
    assert prof_de.json()["data"]["sample_rows"][0]["email"].startswith("***@")

    # 5. SQL Workbench Injection & File-Read Prevention (sqlglot AST gate)
    bad_queries = [
        "DROP TABLE gold.fact_orders",
        "SELECT * FROM read_parquet('/etc/passwd')",
        "SELECT 1; DELETE FROM gold.fact_orders",
        "COPY (SELECT 1) TO 'hacked.csv'",
    ]
    for q in bad_queries:
        res = client.post("/api/v1/workbench/query", headers=admin_alpha, json={"sql": q})
        assert res.status_code in (400, 403), f"Query should have been blocked: {q}"

    # 6. Viewer cannot query Silver layer in Workbench, only Gold
    viewer_silver = client.post(
        "/api/v1/workbench/query",
        headers=viewer_alpha,
        json={"sql": "SELECT * FROM silver.dim_customers_scd2 LIMIT 5"},
    )
    assert viewer_silver.status_code == 403

    viewer_gold = client.post(
        "/api/v1/workbench/query",
        headers=viewer_alpha,
        json={"sql": "SELECT * FROM gold.mart_revenue_daily LIMIT 5"},
    )
    assert viewer_gold.status_code == 200
    assert viewer_gold.json()["data"]["row_count"] > 0
