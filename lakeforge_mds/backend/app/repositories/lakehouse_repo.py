from __future__ import annotations

import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import polars as pl
import pyarrow.parquet as pq

from app.core.config import get_settings

_SAFE_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


class LakehouseRepository:
    """Tenant-isolated local Parquet + DuckDB Lakehouse storage engine.

    Enforces:
    - Strict path canonicalization inside `data_lake/tenant={tenant_id}/`
    - Hive-partitioned Parquet writes for Bronze & Quarantine (DLQ)
    - Atomic staging (.tmp) -> rename commits for Silver & Gold snapshots
    """

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self.root_dir = (root_dir or get_settings().data_lake_path).resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_segment(value: str, label: str) -> str:
        if not _SAFE_SEGMENT_RE.match(value):
            raise ValueError(f"Unsafe {label} identifier: {value!r}")
        return value

    def tenant_root(self, tenant_id: str) -> Path:
        safe_tenant = self._validate_segment(tenant_id, "tenant_id")
        target = (self.root_dir / f"tenant={safe_tenant}").resolve()
        if self.root_dir not in target.parents and target != self.root_dir:
            raise PermissionError("Path traversal blocked outside lakehouse root.")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def layer_table_dir(self, tenant_id: str, layer: str, table_name: str) -> Path:
        safe_layer = self._validate_segment(layer, "layer")
        safe_table = self._validate_segment(table_name, "table_name")
        target = (self.tenant_root(tenant_id) / safe_layer / safe_table).resolve()
        if self.tenant_root(tenant_id) not in target.parents:
            raise PermissionError("Path traversal blocked outside tenant boundary.")
        target.mkdir(parents=True, exist_ok=True)
        return target

    def write_bronze_partition(
        self,
        tenant_id: str,
        table_name: str,
        df: pl.DataFrame,
        *,
        ingest_dt: str,
        run_id: str,
    ) -> Path:
        """Write an immutable Bronze Hive-partitioned Parquet file atomically."""
        safe_dt = self._validate_segment(ingest_dt, "ingest_dt")
        safe_run = self._validate_segment(run_id, "run_id")
        part_dir = self.layer_table_dir(tenant_id, "bronze", table_name) / f"ingest_dt={safe_dt}"
        part_dir.mkdir(parents=True, exist_ok=True)

        final_path = part_dir / f"batch_{safe_run}_{uuid.uuid4().hex[:8]}.parquet"
        tmp_path = part_dir / f".tmp_{uuid.uuid4().hex}.parquet"
        try:
            df.write_parquet(tmp_path, compression="zstd")
            os.replace(tmp_path, final_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return final_path

    def write_quarantine_partition(
        self,
        tenant_id: str,
        table_name: str,
        df: pl.DataFrame,
        *,
        ingest_dt: str,
        run_id: str,
    ) -> Path:
        """Write rejected/drift rows into tenant-isolated Dead Letter Queue Parquet."""
        safe_dt = self._validate_segment(ingest_dt, "ingest_dt")
        safe_run = self._validate_segment(run_id, "run_id")
        part_dir = self.layer_table_dir(tenant_id, "quarantine", table_name) / f"ingest_dt={safe_dt}"
        part_dir.mkdir(parents=True, exist_ok=True)

        final_path = part_dir / f"dlq_{safe_run}_{uuid.uuid4().hex[:8]}.parquet"
        tmp_path = part_dir / f".tmp_{uuid.uuid4().hex}.parquet"
        try:
            df.write_parquet(tmp_path, compression="zstd")
            os.replace(tmp_path, final_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return final_path

    def write_snapshot_atomic(
        self,
        tenant_id: str,
        layer: str,
        table_name: str,
        arrow_table: Any,
    ) -> Tuple[Path, int, int]:
        """Atomically write Silver/Gold snapshot Parquet file via temp file + rename."""
        table_dir = self.layer_table_dir(tenant_id, layer, table_name)
        final_path = table_dir / "latest.parquet"
        tmp_path = table_dir / f".tmp_{uuid.uuid4().hex}.parquet"
        try:
            pq.write_table(arrow_table, tmp_path, compression="zstd")
            os.replace(tmp_path, final_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        row_count = arrow_table.num_rows
        size_bytes = final_path.stat().st_size if final_path.exists() else 0
        return final_path, row_count, size_bytes

    def clear_layer_table(self, tenant_id: str, layer: str, table_name: str) -> None:
        table_dir = self.layer_table_dir(tenant_id, layer, table_name)
        if table_dir.exists():
            shutil.rmtree(table_dir)
        table_dir.mkdir(parents=True, exist_ok=True)

    def list_parquet_files(self, tenant_id: str, layer: str, table_name: str) -> List[Path]:
        table_dir = self.layer_table_dir(tenant_id, layer, table_name)
        return sorted(table_dir.rglob("*.parquet"))

    def table_stats(self, tenant_id: str, layer: str, table_name: str) -> Dict[str, Any]:
        files = self.list_parquet_files(tenant_id, layer, table_name)
        if not files:
            return {"exists": False, "file_count": 0, "row_count": 0, "size_bytes": 0}
        total_rows = 0
        total_bytes = 0
        for f in files:
            total_bytes += f.stat().st_size
            try:
                pf = pq.ParquetFile(f)
                total_rows += pf.metadata.num_rows
            except Exception:
                continue
        return {
            "exists": True,
            "file_count": len(files),
            "row_count": total_rows,
            "size_bytes": total_bytes,
            "last_modified": datetime.fromtimestamp(
                max(f.stat().st_mtime for f in files), tz=timezone.utc
            ).isoformat(),
        }

    def create_duckdb_session(
        self,
        tenant_id: str,
        *,
        allowed_layers: Optional[List[str]] = None,
        mask_pii: bool = False,
    ) -> duckdb.DuckDBPyConnection:
        """Create an isolated in-memory DuckDB connection with tenant-only views registered."""
        con = duckdb.connect(database=":memory:")
        con.execute("SET TimeZone = 'UTC'")
        layers = allowed_layers or ["bronze", "silver", "gold"]
        tenant_dir = self.tenant_root(tenant_id)

        for layer in layers:
            layer_dir = tenant_dir / layer
            if not layer_dir.exists():
                continue
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {layer}")
            for table_dir in sorted(layer_dir.iterdir()):
                if not table_dir.is_dir():
                    continue
                table_name = table_dir.name
                parquet_files = sorted(table_dir.rglob("*.parquet"))
                if not parquet_files:
                    continue

                if layer == "bronze":
                    glob_pattern = (table_dir / "**" / "*.parquet").as_posix()
                    source_expr = (
                        f"read_parquet('{glob_pattern}', hive_partitioning=true, union_by_name=true)"
                    )
                else:
                    latest_file = table_dir / "latest.parquet"
                    if not latest_file.exists():
                        continue
                    source_expr = f"read_parquet('{latest_file.as_posix()}')"

                con.execute(f"CREATE OR REPLACE VIEW {layer}.{table_name} AS SELECT * FROM {source_expr}")

                if mask_pii and table_name in (
                    "customers",
                    "dim_customers_scd2",
                    "github_commits",
                    "dim_contributors_scd2",
                ):
                    cols_info = con.execute(f"DESCRIBE {layer}.{table_name}").fetchall()
                    select_parts: List[str] = []
                    for col_row in cols_info:
                        cname = col_row[0]
                        if cname in ("email", "author_email"):
                            select_parts.append(
                                f"CASE WHEN \"{cname}\" IS NULL THEN NULL ELSE CONCAT('***@', SPLIT_PART(CAST(\"{cname}\" AS VARCHAR), '@', 2)) END AS \"{cname}\""
                            )
                        elif cname == "phone":
                            select_parts.append(
                                "CASE WHEN phone IS NULL THEN NULL ELSE CONCAT('***-', RIGHT(CAST(phone AS VARCHAR), 4)) END AS phone"
                            )
                        elif cname == "full_name":
                            select_parts.append(
                                "CONCAT(LEFT(CAST(full_name AS VARCHAR), 1), '*** [MASKED]') AS full_name"
                            )
                        else:
                            select_parts.append(f'"{cname}"')
                    masked_sql = f"CREATE OR REPLACE VIEW {layer}.{table_name} AS SELECT {', '.join(select_parts)} FROM {source_expr}"
                    con.execute(masked_sql)

        return con

    def read_parquet_sample(self, parquet_path: str, tenant_id: str, limit: int = 25) -> List[Dict[str, Any]]:
        """Safely read sample rows from a tenant-owned parquet file."""
        resolved = Path(parquet_path).resolve()
        tenant_dir = self.tenant_root(tenant_id)
        if tenant_dir not in resolved.parents:
            raise PermissionError("Unauthorized file access outside tenant lakehouse boundary.")
        if not resolved.exists():
            return []
        df = pl.read_parquet(resolved).head(limit)
        return df.to_dicts()
