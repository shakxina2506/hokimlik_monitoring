from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentVersion
from app.models.enums import ChannelSource
from app.models.task import Task
from app.models.user import User
from app.services.audit_service import append_audit_log


class UnsortedError(Exception):
    """Saralanmagan hujjat bilan ishlashdagi xatolik."""


async def assign_unsorted_document_to_task(
    db: AsyncSession,
    *,
    document: Document,
    task: Task,
    actor: User,
    channel: ChannelSource,
) -> Document:
    """Mas'ul shaxs 'Saralanmagan' hujjatni aniq topshiriqqa qo'lda biriktiradi."""
    if not document.is_unsorted and document.task_id is not None:
        raise UnsortedError("Bu hujjat allaqachon biriktirilgan.")

    document.task_id = task.id
    document.is_unsorted = False

    await append_audit_log(
        db,
        action="document.unsorted_assigned",
        entity_type="document",
        entity_id=document.id,
        channel=channel,
        actor_user_id=actor.id,
        actor_telegram_id=actor.telegram_id,
        payload={"task_code": task.task_code},
    )
    return document


async def find_duplicate_sha256_versions(
    db: AsyncSession,
    *,
    sha256_hash: str,
    exclude_version_id: int | None = None,
) -> list[DocumentVersion]:
    """Bir xil SHA-256 raqamli izga ega avval yuklangan hujjatlarni topadi."""
    stmt = select(DocumentVersion).where(DocumentVersion.sha256_hash == sha256_hash)
    if exclude_version_id is not None:
        stmt = stmt.where(DocumentVersion.id != exclude_version_id)
    return list((await db.execute(stmt)).scalars().all())


async def get_unsorted_older_than_24h(db: AsyncSession) -> list[Document]:
    """'Saralanmagan' ro'yxatida 24 soatdan ortiq turgan materiallar (ertalabki hisobot uchun)."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    stmt = (
        select(Document)
        .where(Document.is_unsorted.is_(True), Document.created_at <= cutoff)
        .order_by(Document.created_at.asc())
    )
    return list((await db.execute(stmt)).scalars().all())