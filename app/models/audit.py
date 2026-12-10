import hashlib
import json
from datetime import datetime, timezone
from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.enums import ChannelSource


class AuditLog(Base):
    """Faqat qo'shiladigan (append-only) jurnal; har bir yozuv avvalgi yozuv hash'iga bog'langan."""
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(
        Integer().with_variant(BigInteger, "postgresql"),
        primary_key=True,
        autoincrement=True,
    )
    sequence_no: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    actor_telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    channel: Mapped[ChannelSource] = mapped_column(
        Enum(ChannelSource, create_type=False),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)

    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    record_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)


def compute_audit_hash(
    sequence_no: int,
    occurred_at_iso: str,
    actor_user_id: int | None,
    channel: str,
    action: str,
    entity_type: str,
    entity_id: str,
    payload_json: str,
    prev_hash: str,
) -> str:
    canonical = json.dumps(
        {
            "seq": sequence_no,
            "ts": occurred_at_iso,
            "actor": actor_user_id,
            "channel": channel,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "payload": payload_json,
            "prev_hash": prev_hash,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()