from datetime import datetime
from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.models.enums import DelayOwner, ExpectedDocType, SignatureStage, TaskStatus


class WorkCalendarDay(Base):
    """Ish kunlari va bayramlar taqvimi (kechikish hisobi uchun)."""
    __tablename__ = "work_calendar_days"

    id: Mapped[int] = mapped_column(primary_key=True)
    date_iso: Mapped[str] = mapped_column(String(10), unique=True, index=True, nullable=False)
    is_working_day: Mapped[bool] = mapped_column(Boolean, nullable=False)
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)


class Task(Base, TimestampMixin):
    """Topshiriq jadvali (masalan, T-00042)."""
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_code: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    direction_id: Mapped[int] = mapped_column(ForeignKey("directions.id"), nullable=False)
    source_group_id: Mapped[int | None] = mapped_column(ForeignKey("telegram_groups.id"), nullable=True)
    telegram_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    assignee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    zam_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    davlat_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)

    is_hokim_task: Mapped[bool] = mapped_column(Boolean, default=False, index=True, nullable=False)
    require_live_photo: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expected_doc_type: Mapped[ExpectedDocType] = mapped_column(
        Enum(ExpectedDocType, create_type=False),
        default=ExpectedDocType.ANY_FILE,
        nullable=False,
    )

    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, create_type=False),
        default=TaskStatus.YANGI,
        index=True,
        nullable=False,
    )
    current_stage_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    original_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_deadline_extended: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    submitted_on_time: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    zam_signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    zam_signed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    davlat_signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    davlat_signed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    transitions: Mapped[list["TaskTransition"]] = relationship(
        back_populates="task",
        order_by="TaskTransition.id",
    )
    signatures: Mapped[list["TaskSignature"]] = relationship(
        back_populates="task",
        order_by="TaskSignature.id",
    )


class TaskTransition(Base, TimestampMixin):
    """Har bir holat o'zgarishi va kechikish kim sababli bo'lgani."""
    __tablename__ = "task_transitions"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True, nullable=False)
    from_status: Mapped[TaskStatus | None] = mapped_column(
        Enum(TaskStatus, create_type=False),
        nullable=True,
    )
    to_status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, create_type=False),
        nullable=False,
    )
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)

    delay_owner: Mapped[DelayOwner] = mapped_column(
        Enum(DelayOwner, create_type=False),
        default=DelayOwner.NONE,
        nullable=False,
    )
    delay_hours: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    task: Mapped[Task] = relationship(back_populates="transitions")


class TaskSignature(Base):
    """Imzo yozuvi: kim, qaysi bosqich, aniq vaqt va imzolangan fayllar SHA-256 izi."""
    __tablename__ = "task_signatures"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True, nullable=False)
    signer_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    acting_for_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    stage: Mapped[SignatureStage] = mapped_column(
        Enum(SignatureStage, create_type=False),
        nullable=False,
    )
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    is_invalidated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    task: Mapped[Task] = relationship(back_populates="signatures")