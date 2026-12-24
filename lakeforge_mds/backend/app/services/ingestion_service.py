from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import polars as pl
from sqlalchemy.orm import Session

from app.domain.contracts import ColumnContract, SOURCE_CONTRACTS, SourceDatasetContract
from app.domain.schemas import SchemaEvolutionPolicy
from app.models.metadata_models import QuarantineBatch
from app.repositories.lakehouse_repo import LakehouseRepository
from app.repositories.ledger_repo import AuditLedgerRepository
from app.repositories.metadata_repo import MetadataRepository


@dataclass
class IngestionOutcome:
    source_table: str
    rows_received: int
    rows_ingested: int
    rows_quarantined: int
    schema_version: int
    schema_evolution_status: str
    new_watermark: Optional[str]
    quarantine_batch_id: Optional[str]
    message: str


def _infer_logical_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "int64"
    if isinstance(value, float):
        return "float64"
    return "string"


def _coerce_and_validate_row(
    row: Dict[str, Any],
    contract: SourceDatasetContract,
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Validate a single raw record against its declarative ColumnContracts."""
    errors: List[str] = []
    cleaned: Dict[str, Any] = {}

    for col in contract.columns:
        val = row.get(col.name)
        if val is None or (isinstance(val, str) and val.strip() == ""):
            if not col.nullable:
                errors.append(f"NULL_VIOLATION:{col.name}")
                continue
            cleaned[col.name] = None
            continue

        # Type coercion & checks
        try:
            if col.dtype == "int64":
                if isinstance(val, bool):
                    raise ValueError("bool is not int64")
                num = int(val)
                if col.min_value is not None and num < col.min_value:
                    errors.append(f"RANGE_MIN_VIOLATION:{col.name}={num}<{col.min_value}")
                if col.max_value is not None and num > col.max_value:
                    errors.append(f"RANGE_MAX_VIOLATION:{col.name}={num}>{col.max_value}")
                cleaned[col.name] = num
            elif col.dtype == "float64":
                if isinstance(val, bool):
                    raise ValueError("bool is not float64")
                num_f = float(val)
                if col.min_value is not None and num_f < col.min_value:
                    errors.append(f"RANGE_MIN_VIOLATION:{col.name}={num_f}<{col.min_value}")
                if col.max_value is not None and num_f > col.max_value:
                    errors.append(f"RANGE_MAX_VIOLATION:{col.name}={num_f}>{col.max_value}")
                cleaned[col.name] = num_f
            elif col.dtype == "datetime":
                if isinstance(val, datetime):
                    dt_str = val.astimezone(timezone.utc).isoformat()
                else:
                    parsed = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
                    dt_str = parsed.astimezone(timezone.utc).isoformat()
                cleaned[col.name] = dt_str
            else:
                sval = str(val)
                if col.accepted_values and sval not in col.accepted_values:
                    errors.append(f"ACCEPTED_VALUE_VIOLATION:{col.name}={sval}")
                cleaned[col.name] = sval
        except (ValueError, TypeError):
            errors.append(f"TYPE_MISMATCH:{col.name}:{type(val).__name__}")

    # Preserve extra columns if schema evolved additively
    known_names = set(contract.required_columns)
    for k, v in row.items():
        if k not in known_names:
            cleaned[k] = v

    if errors:
        return None, errors
    return cleaned, []


class IngestionService:
    """Incremental high-watermark ELT ingestion with Schema Registry & Dead Letter Queue."""

    def __init__(self, lakehouse: Optional[LakehouseRepository] = None) -> None:
        self.lakehouse = lakehouse or LakehouseRepository()
        self.meta_repo = MetadataRepository()
        self.ledger_repo = AuditLedgerRepository()

    def _evaluate_schema_evolution(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: Optional[str],
        contract: SourceDatasetContract,
        records: List[Dict[str, Any]],
        schema_policy: SchemaEvolutionPolicy,
    ) -> Tuple[int, str, Dict[str, Any], bool]:
        """Compare incoming schema against Schema Registry and apply evolution policy.

        Returns: (version, status, diff_summary, is_breaking_blocked)
        """
        dataset_name = f"bronze.{contract.table_name}"
        active = self.meta_repo.get_active_schema(db, tenant_id, dataset_name)
        baseline_schema = json.loads(active.schema_json) if active else dict(contract.schema_map)

        # Infer incoming columns from batch
        incoming_cols: Dict[str, str] = {}
        for rec in records[:50]:
            for k, v in rec.items():
                if k not in incoming_cols and v is not None:
                    if k in contract.schema_map:
                        # Check for obvious breaking type corruption (e.g. string in numeric col)
                        expected = contract.schema_map[k]
                        inferred = _infer_logical_type(v)
                        if expected in ("float64", "int64") and inferred == "string":
                            incoming_cols[k] = "string"
                        else:
                            incoming_cols[k] = expected
                    else:
                        incoming_cols[k] = _infer_logical_type(v)

        missing_required = [c for c in contract.required_columns if c not in incoming_cols]
        added_columns = {k: v for k, v in incoming_cols.items() if k not in baseline_schema}
        type_mismatches = {
            k: {"expected": contract.schema_map[k], "actual": incoming_cols[k]}
            for k in contract.schema_map
            if k in incoming_cols and incoming_cols[k] != contract.schema_map[k]
        }

        diff_summary = {
            "added_columns": added_columns,
            "missing_required": missing_required,
            "type_mismatches": type_mismatches,
        }

        if active is None:
            initial = self.meta_repo.register_schema_version(
                db,
                tenant_id=tenant_id,
                dataset_name=dataset_name,
                schema_map=dict(contract.schema_map),
                diff_summary={"initial_registration": True},
                evolution_status="BASELINE",
            )
            active = initial

        # Breaking drift detected
        if missing_required or type_mismatches:
            self.ledger_repo.append_entry(
                db,
                tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                event_type="SCHEMA_DRIFT_BREAKING_DETECTED",
                entity_type="schema_registry",
                entity_id=dataset_name,
                previous_state={"version": active.version, "schema": baseline_schema},
                new_state={"diff": diff_summary, "policy": schema_policy.value},
            )
            return active.version, "BREAKING_DRIFT_QUARANTINED", diff_summary, True

        # Additive drift detected
        if added_columns:
            if schema_policy == SchemaEvolutionPolicy.STRICT:
                self.ledger_repo.append_entry(
                    db,
                    tenant_id=tenant_id,
                    actor_user_id=actor_user_id,
                    event_type="SCHEMA_DRIFT_STRICT_REJECTED",
                    entity_type="schema_registry",
                    entity_id=dataset_name,
                    previous_state={"version": active.version},
                    new_state={"added_columns": added_columns},
                )
                return active.version, "STRICT_DRIFT_REJECTED", diff_summary, True

            if schema_policy == SchemaEvolutionPolicy.QUARANTINE_DRIFT:
                return active.version, "ADDITIVE_DRIFT_QUARANTINED", diff_summary, True

            # ADDITIVE_EVOLVE -> register new version in Schema Registry
            merged_schema = {**baseline_schema, **added_columns}
            new_ver = self.meta_repo.register_schema_version(
                db,
                tenant_id=tenant_id,
                dataset_name=dataset_name,
                schema_map=merged_schema,
                diff_summary=diff_summary,
                evolution_status="ADDITIVE_EVOLVED",
            )
            self.ledger_repo.append_entry(
                db,
                tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                event_type="SCHEMA_EVOLVED_ADDITIVE",
                entity_type="schema_registry",
                entity_id=dataset_name,
                previous_state={"version": active.version, "column_count": len(baseline_schema)},
                new_state={"version": new_ver.version, "added_columns": added_columns},
            )
            return new_ver.version, "ADDITIVE_EVOLVED", diff_summary, False

        return active.version, "MATCHED", diff_summary, False

    def ingest_source_batch(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: Optional[str],
        run_id: str,
        source_table: str,
        records: List[Dict[str, Any]],
        schema_policy: SchemaEvolutionPolicy,
        full_refresh: bool = False,
    ) -> IngestionOutcome:
        if source_table not in SOURCE_CONTRACTS:
            raise ValueError(f"Unknown source contract: {source_table}")
        contract = SOURCE_CONTRACTS[source_table]

        if not records:
            return IngestionOutcome(
                source_table=source_table,
                rows_received=0,
                rows_ingested=0,
                rows_quarantined=0,
                schema_version=1,
                schema_evolution_status="EMPTY_BATCH",
                new_watermark=None,
                quarantine_batch_id=None,
                message="No incoming rows in batch.",
            )

        ingest_ts = datetime.now(timezone.utc)
        ingest_dt = ingest_ts.strftime("%Y-%m-%d")

        if full_refresh:
            self.lakehouse.clear_layer_table(tenant_id, "bronze", source_table)

        schema_ver, evo_status, diff_summary, blocked_entire_batch = self._evaluate_schema_evolution(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            contract=contract,
            records=records,
            schema_policy=schema_policy,
        )

        # If breaking schema drift blocks entire batch -> route whole batch to DLQ Quarantine
        if blocked_entire_batch:
            dlq_rows = [
                {
                    "_dlq_run_id": run_id,
                    "_dlq_reasons": evo_status,
                    "_dlq_raw_payload": json.dumps(rec, default=str),
                }
                for rec in records
            ]
            dlq_df = pl.DataFrame(dlq_rows)
            dlq_path = self.lakehouse.write_quarantine_partition(
                tenant_id, source_table, dlq_df, ingest_dt=ingest_dt, run_id=run_id
            )
            q_batch = QuarantineBatch(
                tenant_id=tenant_id,
                run_id=run_id,
                source_table=source_table,
                parquet_path=str(dlq_path),
                row_count=len(records),
                reason_summary_json=json.dumps({evo_status: len(records), "schema_diff": diff_summary}),
                sample_rows_json=json.dumps(dlq_rows[:10], default=str),
                status="OPEN",
            )
            db.add(q_batch)
            db.flush()
            self.ledger_repo.append_entry(
                db,
                tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                event_type="BATCH_QUARANTINED_SCHEMA_DRIFT",
                entity_type="quarantine_batch",
                entity_id=q_batch.id,
                new_state={"source_table": source_table, "row_count": len(records), "status": evo_status},
            )
            return IngestionOutcome(
                source_table=source_table,
                rows_received=len(records),
                rows_ingested=0,
                rows_quarantined=len(records),
                schema_version=schema_ver,
                schema_evolution_status=evo_status,
                new_watermark=None,
                quarantine_batch_id=q_batch.id,
                message=f"Entire batch quarantined due to {evo_status}: {diff_summary}",
            )

        # Row-level contract validation & splitting into Valid vs DLQ
        valid_rows: List[Dict[str, Any]] = []
        invalid_rows: List[Dict[str, Any]] = []
        reason_counts: Dict[str, int] = {}

        for rec in records:
            cleaned, errs = _coerce_and_validate_row(rec, contract)
            if cleaned is not None:
                cleaned["_ingest_run_id"] = run_id
                cleaned["_ingested_at"] = ingest_ts.isoformat()
                cleaned["_schema_version"] = schema_ver
                valid_rows.append(cleaned)
            else:
                for e in errs:
                    code = e.split(":")[0]
                    reason_counts[code] = reason_counts.get(code, 0) + 1
                invalid_rows.append(
                    {
                        "_dlq_run_id": run_id,
                        "_dlq_reasons": "; ".join(errs),
                        "_dlq_raw_payload": json.dumps(rec, default=str),
                    }
                )

        quarantine_batch_id: Optional[str] = None
        if invalid_rows:
            dlq_df = pl.DataFrame(invalid_rows)
            dlq_path = self.lakehouse.write_quarantine_partition(
                tenant_id, source_table, dlq_df, ingest_dt=ingest_dt, run_id=run_id
            )
            q_batch = QuarantineBatch(
                tenant_id=tenant_id,
                run_id=run_id,
                source_table=source_table,
                parquet_path=str(dlq_path),
                row_count=len(invalid_rows),
                reason_summary_json=json.dumps(reason_counts),
                sample_rows_json=json.dumps(invalid_rows[:10], default=str),
                status="OPEN",
            )
            db.add(q_batch)
            db.flush()
            quarantine_batch_id = q_batch.id
            self.ledger_repo.append_entry(
                db,
                tenant_id=tenant_id,
                actor_user_id=actor_user_id,
                event_type="ROWS_QUARANTINED_DLQ",
                entity_type="quarantine_batch",
                entity_id=q_batch.id,
                new_state={"source_table": source_table, "row_count": len(invalid_rows), "reasons": reason_counts},
            )

        new_watermark: Optional[str] = None
        if valid_rows:
            valid_df = pl.DataFrame(valid_rows)
            self.lakehouse.write_bronze_partition(
                tenant_id, source_table, valid_df, ingest_dt=ingest_dt, run_id=run_id
            )
            wm_col = contract.watermark_column
            wm_values = [str(r[wm_col]) for r in valid_rows if r.get(wm_col) is not None]
            if wm_values:
                new_watermark = max(wm_values)
                self.meta_repo.upsert_watermark(
                    db,
                    tenant_id=tenant_id,
                    source_table=source_table,
                    watermark_column=wm_col,
                    new_watermark_value=new_watermark,
                    run_id=run_id,
                    rows_added=len(valid_rows),
                )

        return IngestionOutcome(
            source_table=source_table,
            rows_received=len(records),
            rows_ingested=len(valid_rows),
            rows_quarantined=len(invalid_rows),
            schema_version=schema_ver,
            schema_evolution_status=evo_status,
            new_watermark=new_watermark,
            quarantine_batch_id=quarantine_batch_id,
            message=(
                f"Ingested {len(valid_rows)}/{len(records)} rows to bronze.{source_table} "
                f"(quarantined={len(invalid_rows)}, schema=v{schema_ver} [{evo_status}])."
            ),
        )
