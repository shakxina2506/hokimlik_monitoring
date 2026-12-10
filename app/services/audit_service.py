import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditLog, compute_audit_hash
from app.models.enums import ChannelSource

GENESIS_HASH = "0" * 64


def _to_utc_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def _canonical_payload(payload: dict[str, Any] | None) -> str:
    return json.dumps(
        payload or {},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


async def append_audit_log(
    db: AsyncSession,
    *,
    action: str,
    entity_type: str,
    entity_id: str | int,
    channel: ChannelSource,
    actor_user_id: int | None = None,
    actor_telegram_id: int | None = None,
    payload: dict[str, Any] | None = None,
) -> AuditLog:
    """Faqat qo'shiladigan (append-only) hash-zanjirli jurnalga yozuv qo'shadi."""
    last_stmt = select(AuditLog).order_by(AuditLog.sequence_no.desc()).limit(1)
    last_row = (await db.execute(last_stmt)).scalar_one_or_none()

    next_seq = 1 if last_row is None else int(last_row.sequence_no) + 1
    prev_hash = GENESIS_HASH if last_row is None else last_row.record_hash

    occurred_at = datetime.now(timezone.utc)
    occurred_at_iso = _to_utc_iso(occurred_at)
    payload_json = _canonical_payload(payload)
    entity_id_str = str(entity_id)
    channel_val = channel.value if isinstance(channel, ChannelSource) else str(channel)

    record_hash = compute_audit_hash(
        sequence_no=next_seq,
        occurred_at_iso=occurred_at_iso,
        actor_user_id=actor_user_id,
        channel=channel_val,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id_str,
        payload_json=payload_json,
        prev_hash=prev_hash,
    )

    entry = AuditLog(
        sequence_no=next_seq,
        occurred_at=occurred_at,
        actor_user_id=actor_user_id,
        actor_telegram_id=actor_telegram_id,
        channel=ChannelSource(channel_val),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id_str,
        payload_json=payload_json,
        prev_hash=prev_hash,
        record_hash=record_hash,
    )
    db.add(entry)
    await db.flush()
    return entry


async def verify_audit_chain(db: AsyncSession) -> tuple[bool, int | None]:
    """Butun jurnal zanjiri buzilmaganligini tekshiradi. (True, None) yoki (False, buzilgan_seq)."""
    stmt = select(AuditLog).order_by(AuditLog.sequence_no.asc())
    rows = (await db.execute(stmt)).scalars().all()

    expected_prev = GENESIS_HASH
    for idx, row in enumerate(rows, start=1):
        seq = int(row.sequence_no)
        if seq != idx or row.prev_hash != expected_prev:
            return False, seq

        channel_val = row.channel.value if isinstance(row.channel, ChannelSource) else str(row.channel)
        recomputed = compute_audit_hash(
            sequence_no=seq,
            occurred_at_iso=_to_utc_iso(row.occurred_at),
            actor_user_id=row.actor_user_id,
            channel=channel_val,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=str(row.entity_id),
            payload_json=row.payload_json,
            prev_hash=row.prev_hash,
        )
        if recomputed != row.record_hash:
            return False, seq
        expected_prev = row.record_hash

    return True, None