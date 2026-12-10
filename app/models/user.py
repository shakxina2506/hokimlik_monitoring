
from datetime import datetime
from sqlalchemy import BigInteger, Boolean, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin
from app.models.enums import RegistrationStatus, UserRole


class Direction(Base, TimestampMixin):
    """6 ta yo'nalish (har birini mas'ul zam boshqaradi)."""
    __tablename__ = "directions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    zam_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    groups: Mapped[list["TelegramGroup"]] = relationship(back_populates="direction")


class TelegramGroup(Base, TimestampMixin):
    """Bot admin bo'lgan va panelda biriktirilgan Telegram guruhlari."""
    __tablename__ = "telegram_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    group_type: Mapped[str] = mapped_column(String(32), default="zam_group", nullable=False)
    direction_id: Mapped[int | None] = mapped_column(ForeignKey("directions.id"), nullable=True)
    mahalla_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pending_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    direction: Mapped[Direction | None] = relationship(back_populates="groups")


class User(Base, TimestampMixin):
    """Tizim foydalanuvchilari (Hokim, Davlat aka, 6 zam, ijrochilar, administrator)."""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True, nullable=True)
    phone_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    position: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mahalla_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, create_type=False),
        default=UserRole.IJROCHI,
        nullable=False,
    )
    status: Mapped[RegistrationStatus] = mapped_column(
        Enum(RegistrationStatus, create_type=False),
        default=RegistrationStatus.PENDING,
        nullable=False,
    )
    direction_id: Mapped[int | None] = mapped_column(ForeignKey("directions.id"), nullable=True)
    is_active_employee: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class ActingSignerDelegation(Base, TimestampMixin):
    """Davlat aka yoki zam ta'til/safarda bo'lganda vaqtincha imzochi tayinlash."""
    __tablename__ = "acting_signer_delegations"

    id: Mapped[int] = mapped_column(primary_key=True)
    principal_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    acting_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)