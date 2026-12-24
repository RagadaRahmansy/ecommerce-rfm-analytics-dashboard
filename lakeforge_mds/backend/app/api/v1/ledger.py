from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth
from app.domain.schemas import ApiResponse
from app.repositories.db import get_db
from app.repositories.ledger_repo import AuditLedgerRepository

router = APIRouter(prefix="/ledger", tags=["Immutable Append-Only Audit Ledger"])


@router.get("/entries", response_model=ApiResponse[List[Dict[str, Any]]])
def list_ledger_entries(
    event_type: Optional[str] = None,
    limit: int = 80,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[List[Dict[str, Any]]]:
    repo = AuditLedgerRepository()
    entries = repo.list_entries(
        db, tenant_id=auth.tenant_id, limit=min(limit, 250), event_type=event_type
    )
    return ApiResponse(
        message="Immutable audit ledger entries retrieved.",
        data=[
            {
                "id": e.id,
                "event_type": e.event_type,
                "entity_type": e.entity_type,
                "entity_id": e.entity_id,
                "actor_user_id": e.actor_user_id,
                "previous_state": json.loads(e.previous_state_json or "{}"),
                "new_state": json.loads(e.new_state_json or "{}"),
                "entry_hash": e.entry_hash,
                "prev_entry_hash": e.prev_entry_hash,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in entries
        ],
    )


@router.get("/verify", response_model=ApiResponse[Dict[str, Any]])
def verify_ledger_integrity(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ApiResponse[Dict[str, Any]]:
    repo = AuditLedgerRepository()
    verdict = repo.verify_chain_integrity(db, tenant_id=auth.tenant_id)
    return ApiResponse(
        message="Cryptographic hash-chain audit verification complete.",
        data=verdict,
    )
