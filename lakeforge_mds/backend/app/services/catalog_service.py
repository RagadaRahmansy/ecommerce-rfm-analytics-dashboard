from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

import polars as pl
import sqlglot
from sqlglot import exp
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import Permission, has_permission
from app.domain.schemas import SqlWorkbenchResult, UpdateCatalogGovernanceRequest
from app.repositories.lakehouse_repo import LakehouseRepository
from app.repositories.ledger_repo import AuditLedgerRepository
from app.repositories.metadata_repo import MetadataRepository

FORBIDDEN_SQL_FUNCTIONS = {
    "read_parquet",
    "read_csv",
    "read_csv_auto",
    "read_json",
    "read_json_auto",
    "parquet_scan",
    "glob",
    "duckdb_secrets",
    "getenv",
    "current_setting",
}


def _polars_to_json_rows(df: pl.DataFrame) -> List[Dict[str, Any]]:
    """Serialize Polars DataFrame to JSON-safe dicts without relying on OS zoneinfo/tzdata."""
    exprs = [
        pl.col(name).dt.strftime("%Y-%m-%dT%H:%M:%SZ").alias(name)
        if isinstance(dtype, pl.Datetime)
        else pl.col(name)
        for name, dtype in df.schema.items()
    ]
    safe_df = df.select(exprs) if exprs else df
    return [
        {
            k: (str(v) if not isinstance(v, (int, float, bool, type(None))) else v)
            for k, v in rec.items()
        }
        for rec in safe_df.to_dicts()
    ]


class CatalogAndWorkbenchService:
    """Governance Catalog profiling + AST-validated, tenant-isolated read-only SQL Workbench."""

    def __init__(self, lakehouse: Optional[LakehouseRepository] = None) -> None:
        self.lakehouse = lakehouse or LakehouseRepository()
        self.meta_repo = MetadataRepository()
        self.ledger_repo = AuditLedgerRepository()

    def list_catalog(self, db: Session, tenant_id: str) -> List[Dict[str, Any]]:
        assets = self.meta_repo.list_catalog_assets(db, tenant_id)
        schema_versions = self.meta_repo.list_schema_versions(db, tenant_id)
        latest_schema_map: Dict[str, int] = {}
        for sv in schema_versions:
            if sv.is_active:
                latest_schema_map[sv.dataset_name] = sv.version

        out: List[Dict[str, Any]] = []
        for a in assets:
            layer, table_name = a.asset_id.split(".", 1)
            live_stats = (
                self.lakehouse.table_stats(tenant_id, layer, table_name)
                if layer in ("bronze", "silver", "gold")
                else {"exists": True, "row_count": 0, "size_bytes": 0, "file_count": 0}
            )
            out.append(
                {
                    "asset_id": a.asset_id,
                    "layer": a.layer,
                    "owner": a.owner,
                    "tier": a.tier,
                    "sla_seconds": a.sla_seconds,
                    "description": a.description,
                    "tags": json.loads(a.tags_json),
                    "pii_columns": json.loads(a.pii_columns_json),
                    "schema_version": latest_schema_map.get(a.asset_id, 1),
                    "row_count": live_stats["row_count"] or a.last_row_count,
                    "size_bytes": live_stats["size_bytes"] or a.last_size_bytes,
                    "file_count": live_stats.get("file_count", 0),
                    "last_refreshed_at": a.last_refreshed_at.isoformat() if a.last_refreshed_at else None,
                }
            )
        return out

    def profile_asset(
        self,
        db: Session,
        *,
        tenant_id: str,
        asset_id: str,
        user_role: str,
    ) -> Dict[str, Any]:
        asset = self.meta_repo.get_catalog_asset(db, tenant_id, asset_id)
        if asset is None:
            raise KeyError(f"Catalog asset not found: {asset_id}")

        layer, table_name = asset_id.split(".", 1)
        if layer == "quality_gate":
            return {"asset_id": asset_id, "columns": [], "sample_rows": [], "pii_masked": True}

        can_unmask = has_permission(user_role, Permission.VIEW_UNMASKED_PII)
        stats = self.lakehouse.table_stats(tenant_id, layer, table_name)
        if not stats["exists"]:
            return {
                "asset_id": asset_id,
                "row_count": 0,
                "size_bytes": 0,
                "columns": [],
                "sample_rows": [],
                "pii_masked": not can_unmask,
            }

        con = self.lakehouse.create_duckdb_session(
            tenant_id, allowed_layers=[layer], mask_pii=(not can_unmask)
        )
        try:
            desc_rows = con.execute(f"DESCRIBE {layer}.{table_name}").fetchall()
            total_rows = int(con.execute(f"SELECT COUNT(*) FROM {layer}.{table_name}").fetchall()[0][0] or 0)
            col_profiles: List[Dict[str, Any]] = []
            pii_set = set(json.loads(asset.pii_columns_json))

            for col_info in desc_rows:
                cname = col_info[0]
                ctype = col_info[1]
                if cname.startswith("_"):
                    continue
                null_cnt, distinct_cnt = con.execute(
                    f'SELECT COUNT(*) FILTER (WHERE "{cname}" IS NULL), COUNT(DISTINCT "{cname}") '
                    f"FROM {layer}.{table_name}"
                ).fetchall()[0]
                null_pct = round((null_cnt / total_rows) * 100.0, 2) if total_rows > 0 else 0.0
                col_profiles.append(
                    {
                        "name": cname,
                        "dtype": ctype,
                        "is_pii": cname in pii_set,
                        "null_count": int(null_cnt),
                        "null_pct": null_pct,
                        "distinct_count": int(distinct_cnt),
                    }
                )

            sample_df = con.sql(f"SELECT * FROM {layer}.{table_name} LIMIT 15").pl()
            sample_rows = _polars_to_json_rows(sample_df)
        finally:
            con.close()

        return {
            "asset_id": asset_id,
            "layer": layer,
            "owner": asset.owner,
            "tier": asset.tier,
            "tags": json.loads(asset.tags_json),
            "row_count": total_rows,
            "size_bytes": stats["size_bytes"],
            "pii_masked": not can_unmask,
            "columns": col_profiles,
            "sample_rows": sample_rows,
        }

    def update_governance(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: str,
        asset_id: str,
        payload: UpdateCatalogGovernanceRequest,
    ) -> Dict[str, Any]:
        asset = self.meta_repo.get_catalog_asset(db, tenant_id, asset_id)
        if asset is None:
            raise KeyError(f"Catalog asset not found: {asset_id}")

        prev_state = {
            "owner": asset.owner,
            "tier": asset.tier,
            "description": asset.description,
            "tags": json.loads(asset.tags_json),
            "sla_seconds": asset.sla_seconds,
        }

        if payload.owner is not None:
            asset.owner = payload.owner
        if payload.tier is not None:
            asset.tier = payload.tier
        if payload.description is not None:
            asset.description = payload.description
        if payload.tags is not None:
            asset.tags_json = json.dumps(payload.tags)
        if payload.sla_seconds is not None:
            asset.sla_seconds = payload.sla_seconds
        db.flush()

        new_state = {
            "owner": asset.owner,
            "tier": asset.tier,
            "description": asset.description,
            "tags": json.loads(asset.tags_json),
            "sla_seconds": asset.sla_seconds,
        }

        self.ledger_repo.append_entry(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="CATALOG_GOVERNANCE_UPDATED",
            entity_type="catalog_asset",
            entity_id=asset_id,
            previous_state=prev_state,
            new_state=new_state,
        )
        return {"asset_id": asset_id, **new_state}

    @staticmethod
    def validate_safe_readonly_sql(sql: str, allowed_layers: List[str]) -> str:
        """Strictly validate user SQL via sqlglot AST before DuckDB execution.

        Prevents SQL injection, DDL/DML mutations, multi-statement chaining,
        and arbitrary host file reads.
        """
        statements = sqlglot.parse(sql, read="duckdb")
        if len(statements) != 1 or statements[0] is None:
            raise ValueError("Exactly one single SELECT statement is permitted.")

        stmt = statements[0]
        if not isinstance(stmt, (exp.Select, exp.Union)):
            raise PermissionError(
                f"Read-only SQL Workbench only permits SELECT queries (blocked: {type(stmt).__name__})."
            )

        # Block any nested DDL/DML/Command/Pragma/Copy nodes
        forbidden_nodes = (
            exp.Insert,
            exp.Update,
            exp.Delete,
            exp.Drop,
            exp.Create,
            exp.Alter,
            exp.Command,
            exp.Pragma,
            exp.Copy,
            exp.Attach,
            exp.Detach,
        )
        for node in stmt.walk():
            if isinstance(node, forbidden_nodes):
                raise PermissionError(f"Blocked forbidden SQL construct: {type(node).__name__}")
            if isinstance(node, (exp.Anonymous, exp.Func)):
                fname = (node.name or node.sql_name() or "").lower()
                if fname in FORBIDDEN_SQL_FUNCTIONS:
                    raise PermissionError(
                        f"Direct filesystem/system function '{fname}' is prohibited in Workbench."
                    )
            if isinstance(node, exp.Table):
                if node.db and node.db.lower() not in allowed_layers:
                    raise PermissionError(
                        f"Your role is not authorized to query schema '{node.db}'. Allowed: {allowed_layers}"
                    )

        return stmt.sql(dialect="duckdb")

    def execute_workbench_query(
        self,
        *,
        tenant_id: str,
        user_role: str,
        sql: str,
        limit: int = 100,
    ) -> SqlWorkbenchResult:
        settings = get_settings()
        effective_limit = min(limit, settings.workbench_max_rows)
        can_query_all = has_permission(user_role, Permission.QUERY_ALL_LAYERS)
        can_unmask = has_permission(user_role, Permission.VIEW_UNMASKED_PII)
        allowed_layers = ["bronze", "silver", "gold"] if can_query_all else ["gold"]

        validated_sql = self.validate_safe_readonly_sql(sql, allowed_layers)
        bounded_sql = f"SELECT * FROM ({validated_sql}) AS _lf_wb LIMIT {int(effective_limit)}"

        t0 = time.perf_counter()
        con = self.lakehouse.create_duckdb_session(
            tenant_id,
            allowed_layers=allowed_layers,
            mask_pii=(not can_unmask),
        )
        try:
            res_df = con.sql(bounded_sql).pl()
            cols = list(res_df.columns)
            rows = _polars_to_json_rows(res_df)
        finally:
            con.close()

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return SqlWorkbenchResult(
            columns=cols,
            rows=rows,
            row_count=len(rows),
            execution_ms=elapsed_ms,
            pii_masked=(not can_unmask),
            accessible_layers=allowed_layers,
        )
