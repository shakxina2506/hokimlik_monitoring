from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.models.audit import AuditLog
from app.services.audit_service import verify_audit_chain

router = APIRouter(prefix="/audit", tags=["Immutable Audit Log"])


@router.get("/verify-chain")
async def api_verify_audit_chain(db: AsyncSession = Depends(get_db_session)) -> dict:
    is_valid, broken_seq = await verify_audit_chain(db)
    return {
        "chain_valid": is_valid,
        "broken_sequence_no": broken_seq,
    }


@router.get("/logs")
async def list_audit_logs(limit: int = 50, db: AsyncSession = Depends(get_db_session)) -> list[dict]:
    rows = (
        await db.execute(select(AuditLog).order_by(AuditLog.sequence_no.desc()).limit(min(limit, 200)))
    ).scalars().all()
    return [
        {
            "sequence_no": r.sequence_no,
            "occurred_at": r.occurred_at.isoformat(),
            "actor_user_id": r.actor_user_id,
            "channel": r.channel.value,
            "action": r.action,
            "entity_type": r.entity_type,
            "entity_id": r.entity_id,
            "prev_hash": r.prev_hash,
            "record_hash": r.record_hash,
        }
        for r in rows
    ]