from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin
from app.models.enums import ChannelSource, UserRole
from app.models.task import Task
from app.models.user import User
from app.services.audit_service import append_audit_log


class ExtensionDecision(str):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class DeadlineExtensionRequest(Base, TimestampMixin):
    """Muddatni uzaytirish so'rovi (Ijrochi -> Zam fikri -> Davlat aka qarori)."""
    __tablename__ = "deadline_extension_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True, nullable=False)
    requested_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)

    old_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requested_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    zam_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    zam_reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    zam_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    decision: Mapped[str] = mapped_column(String(24), default=ExtensionDecision.PENDING, nullable=False)
    decided_by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ExtensionError(Exception):
    """Muddat uzaytirish qoidalari buzilganda chiqariladi."""


async def request_deadline_extension(
    db: AsyncSession,
    *,
    task: Task,
    requester: User,
    new_due_at: datetime,
    reason: str,
    channel: ChannelSource,
) -> DeadlineExtensionRequest:
    if task.assignee_user_id != requester.id:
        raise ExtensionError("Muddatni uzaytirish so'rovini faqat mas'ul ijrochi yubora oladi.")
    if not reason or not reason.strip():
        raise ExtensionError("Muddatni uzaytirish sababi majburiy.")
    if new_due_at <= task.due_at:
        raise ExtensionError("Yangi muddat joriy muddatdan kech bo'lishi kerak.")

    req = DeadlineExtensionRequest(
        task_id=task.id,
        requested_by_user_id=requester.id,
        reason=reason.strip(),
        old_due_at=task.due_at,
        requested_due_at=new_due_at,
    )
    db.add(req)
    await db.flush()

    await append_audit_log(
        db,
        action="task.extension_requested",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=requester.id,
        actor_telegram_id=requester.telegram_id,
        payload={
            "request_id": req.id,
            "old_due_at": task.due_at.isoformat(),
            "requested_due_at": new_due_at.isoformat(),
            "reason": reason.strip(),
        },
    )
    return req


async def add_zam_extension_comment(
    db: AsyncSession,
    *,
    req: DeadlineExtensionRequest,
    zam: User,
    comment: str,
    channel: ChannelSource,
) -> DeadlineExtensionRequest:
    if zam.role != UserRole.ZAM:
        raise ExtensionError("Fikr bildirish faqat mas'ul Zamga ruxsat etilgan.")
    if not comment or not comment.strip():
        raise ExtensionError("Zam fikri bo'sh bo'lmasligi kerak.")

    req.zam_comment = comment.strip()
    req.zam_reviewed_by_id = zam.id
    req.zam_reviewed_at = datetime.now(timezone.utc)

    task = (await db.execute(select(Task).where(Task.id == req.task_id))).scalar_one()
    await append_audit_log(
        db,
        action="task.extension_zam_commented",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=zam.id,
        actor_telegram_id=zam.telegram_id,
        payload={"request_id": req.id, "zam_comment": req.zam_comment},
    )
    return req


async def decide_deadline_extension(
    db: AsyncSession,
    *,
    req: DeadlineExtensionRequest,
    davlat: User,
    approve: bool,
    channel: ChannelSource,
) -> DeadlineExtensionRequest:
    if davlat.role != UserRole.DAVLAT_AKA:
        raise ExtensionError("Muddatni uzaytirishni faqat Davlat aka tasdiqlaydi yoki rad etadi.")
    if req.decision != ExtensionDecision.PENDING:
        raise ExtensionError("Bu so'rov bo'yicha qaror allaqachon qabul qilingan.")

    now = datetime.now(timezone.utc)
    task = (await db.execute(select(Task).where(Task.id == req.task_id))).scalar_one()

    req.decided_by_user_id = davlat.id
    req.decided_at = now
    if approve:
        req.decision = ExtensionDecision.APPROVED
        # Eski muddat (original_due_at) saqlanadi, joriy muddat (due_at) yangilanadi
        task.due_at = req.requested_due_at
        task.is_deadline_extended = True
    else:
        req.decision = ExtensionDecision.REJECTED

    await append_audit_log(
        db,
        action="task.extension_decided",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=davlat.id,
        actor_telegram_id=davlat.telegram_id,
        payload={
            "request_id": req.id,
            "approved": approve,
            "original_due_at": task.original_due_at.isoformat(),
            "new_due_at": task.due_at.isoformat(),
        },
    )
    return req