from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models.metadata_models import PipelineAuditLedger

GENESIS_HASH = "0" * 64


class AuditLedgerRepository:
    """Strictly Append-Only Audit Ledger with cryptographic hash chaining.

    UPDATE and DELETE operations are intentionally absent to guarantee
    immutable compliance auditing per STANDARDS.md §3.3.
    """

    def append_entry(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: Optional[str],
        event_type: str,
        entity_type: str,
        entity_id: str,
        previous_state: Dict[str, Any] | None = None,
        new_state: Dict[str, Any] | None = None,
    ) -> PipelineAuditLedger:
        prev_row = db.execute(
            select(PipelineAuditLedger)
            .where(PipelineAuditLedger.tenant_id == tenant_id)
            .order_by(desc(PipelineAuditLedger.created_at), desc(PipelineAuditLedger.id))
            .limit(1)
        ).scalar_one_or_none()

        prev_hash = prev_row.entry_hash if prev_row else GENESIS_HASH
        prev_json = json.dumps(previous_state or {}, sort_keys=True, default=str)
        new_json = json.dumps(new_state or {}, sort_keys=True, default=str)

        payload_material = f"{tenant_id}|{event_type}|{entity_type}|{entity_id}|{prev_json}|{new_json}|{prev_hash}"
        entry_hash = hashlib.sha256(payload_material.encode("utf-8")).hexdigest()

        entry = PipelineAuditLedger(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            previous_state_json=prev_json,
            new_state_json=new_json,
            entry_hash=entry_hash,
            prev_entry_hash=prev_hash,
        )
        db.add(entry)
        db.flush()
        return entry

    def list_entries(
        self,
        db: Session,
        *,
        tenant_id: str,
        limit: int = 100,
        event_type: Optional[str] = None,
    ) -> List[PipelineAuditLedger]:
        stmt = select(PipelineAuditLedger).where(PipelineAuditLedger.tenant_id == tenant_id)
        if event_type:
            stmt = stmt.where(PipelineAuditLedger.event_type == event_type)
        stmt = stmt.order_by(desc(PipelineAuditLedger.created_at)).limit(limit)
        return list(db.execute(stmt).scalars().all())

    def verify_chain_integrity(self, db: Session, *, tenant_id: str) -> Dict[str, Any]:
        """Verify cryptographic hash chain continuity across the tenant's ledger."""
        entries = list(
            db.execute(
                select(PipelineAuditLedger)
                .where(PipelineAuditLedger.tenant_id == tenant_id)
                .order_by(PipelineAuditLedger.created_at.asc(), PipelineAuditLedger.id.asc())
            )
            .scalars()
            .all()
        )
        expected_prev = GENESIS_HASH
        broken_ids: List[str] = []
        for row in entries:
            material = (
                f"{row.tenant_id}|{row.event_type}|{row.entity_type}|{row.entity_id}|"
                f"{row.previous_state_json}|{row.new_state_json}|{row.prev_entry_hash}"
            )
            recomputed = hashlib.sha256(material.encode("utf-8")).hexdigest()
            if row.prev_entry_hash != expected_prev or row.entry_hash != recomputed:
                broken_ids.append(row.id)
            expected_prev = row.entry_hash
        return {
            "total_entries": len(entries),
            "is_valid": len(broken_ids) == 0,
            "broken_entry_ids": broken_ids,
        }
