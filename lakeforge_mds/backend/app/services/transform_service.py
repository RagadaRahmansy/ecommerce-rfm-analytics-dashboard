from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.repositories.lakehouse_repo import LakehouseRepository

SQL_MODELS_ROOT = Path(__file__).resolve().parents[1] / "sql_models"


@dataclass
class TransformOutcome:
    asset_id: str
    row_count: int
    size_bytes: int
    output_path: str
    sql_file: str


class TransformationService:
    """Executes versioned DuckDB SQL Medallion models with atomic Parquet commits."""

    def __init__(self, lakehouse: Optional[LakehouseRepository] = None) -> None:
        self.lakehouse = lakehouse or LakehouseRepository()

    def get_model_sql(self, sql_rel_path: str) -> str:
        sql_path = (SQL_MODELS_ROOT / sql_rel_path).resolve()
        if SQL_MODELS_ROOT.resolve() not in sql_path.parents or not sql_path.exists():
            raise FileNotFoundError(f"SQL model not found: {sql_rel_path}")
        return sql_path.read_text(encoding="utf-8")

    def run_sql_model(
        self,
        *,
        tenant_id: str,
        asset_id: str,
        sql_rel_path: str,
    ) -> TransformOutcome:
        layer, table_name = asset_id.split(".", 1)
        sql_text = self.get_model_sql(sql_rel_path)

        con = self.lakehouse.create_duckdb_session(tenant_id, allowed_layers=["bronze", "silver", "gold"])
        try:
            arrow_table = con.sql(sql_text).to_arrow_table()
        finally:
            con.close()

        out_path, row_count, size_bytes = self.lakehouse.write_snapshot_atomic(
            tenant_id=tenant_id,
            layer=layer,
            table_name=table_name,
            arrow_table=arrow_table,
        )
        return TransformOutcome(
            asset_id=asset_id,
            row_count=row_count,
            size_bytes=size_bytes,
            output_path=str(out_path),
            sql_file=sql_rel_path,
        )
