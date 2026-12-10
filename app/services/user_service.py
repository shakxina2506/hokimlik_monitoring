from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import ChannelSource, RegistrationStatus, UserRole
from app.models.user import ActingSignerDelegation, Direction, TelegramGroup, User
from app.services.audit_service import append_audit_log


class UserServiceError(Exception):
    """Foydalanuvchi yoki guruh boshqaruvidagi xatolik."""


def normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit())
    if not digits.startswith("998") and len(digits) == 9:
        digits = f"998{digits}"
    return f"+{digits}" if digits else phone.strip()


async def register_pending_telegram_user(
    db: AsyncSession,
    *,
    telegram_id: int,
    phone_number: str,
    full_name: str,
) -> User:
    """Xodim /start bosib kontakt yuborganda 'pending' holatda saqlaydi."""
    norm_phone = normalize_phone(phone_number)

    by_tg = (await db.execute(select(User).where(User.telegram_id == telegram_id))).scalar_one_or_none()
    if by_tg:
        if not by_tg.is_active_employee or by_tg.status == RegistrationStatus.BLOCKED:
            raise UserServiceError("Sizning akkauntingiz tizimda faol emas yoki bloklangan.")
        return by_tg

    by_phone = (await db.execute(select(User).where(User.phone_number == norm_phone))).scalar_one_or_none()
    if by_phone:
        if not by_phone.is_active_employee or by_phone.status == RegistrationStatus.BLOCKED:
            raise UserServiceError("Bu telefon raqami bo'yicha kirishga ruxsat yo'q.")
        by_phone.telegram_id = telegram_id
        if by_phone.status == RegistrationStatus.PENDING:
            by_phone.status = RegistrationStatus.ACTIVE
        await append_audit_log(
            db,
            action="user.telegram_linked",
            entity_type="user",
            entity_id=by_phone.id,
            channel=ChannelSource.TELEGRAM_DM,
            actor_user_id=by_phone.id,
            actor_telegram_id=telegram_id,
            payload={"phone_number": norm_phone},
        )
        return by_phone

    pending_user = User(
        telegram_id=telegram_id,
        phone_number=norm_phone,
        full_name=full_name.strip() or f"TG-{telegram_id}",
        role=UserRole.IJROCHI,
        status=RegistrationStatus.PENDING,
        is_active_employee=True,
    )
    db.add(pending_user)
    await db.flush()
    await append_audit_log(
        db,
        action="user.pending_registration",
        entity_type="user",
        entity_id=pending_user.id,
        channel=ChannelSource.TELEGRAM_DM,
        actor_user_id=pending_user.id,
        actor_telegram_id=telegram_id,
        payload={"phone_number": norm_phone, "full_name": pending_user.full_name},
    )
    return pending_user


async def approve_user_registration(
    db: AsyncSession,
    *,
    admin: User,
    target_user_id: int,
    role: UserRole,
    expected_phone: str,
    direction_id: int | None = None,
    position: str | None = None,
    mahalla_name: str | None = None,
) -> User:
    """Administrator ro'yxatdagi telefon mos kelganini tekshirib, foydalanuvchini tasdiqlaydi."""
    if admin.role != UserRole.ADMIN:
        raise UserServiceError("Faqat administrator foydalanuvchini tasdiqlay oladi.")

    target = (await db.execute(select(User).where(User.id == target_user_id))).scalar_one_or_none()
    if not target:
        raise UserServiceError("Foydalanuvchi topilmadi.")

    if normalize_phone(target.phone_number) != normalize_phone(expected_phone):
        raise UserServiceError("Telefon raqami ro'yxatdagisiga mos kelmadi; biriktirish taqiqlandi.")

    if role == UserRole.ZAM and direction_id is None:
        raise UserServiceError("Zam roli uchun yo'nalish biriktirilishi shart.")

    target.role = role
    target.status = RegistrationStatus.ACTIVE
    target.is_active_employee = True
    target.direction_id = direction_id
    if position:
        target.position = position.strip()
    if mahalla_name:
        target.mahalla_name = mahalla_name.strip()

    if role == UserRole.ZAM and direction_id is not None:
        direction = (await db.execute(select(Direction).where(Direction.id == direction_id))).scalar_one_or_none()
        if direction:
            direction.zam_user_id = target.id

    await append_audit_log(
        db,
        action="user.approved",
        entity_type="user",
        entity_id=target.id,
        channel=ChannelSource.WEB_PWA,
        actor_user_id=admin.id,
        actor_telegram_id=admin.telegram_id,
        payload={"target_user_id": target.id, "role": role.value, "direction_id": direction_id},
    )
    return target


async def register_pending_group(
    db: AsyncSession,
    *,
    chat_id: int,
    title: str,
) -> TelegramGroup:
    """Bot yangi guruhga qo'shilganda 24 soatlik tasdiq kutish muddati bilan saqlaydi."""
    existing = (await db.execute(select(TelegramGroup).where(TelegramGroup.chat_id == chat_id))).scalar_one_or_none()
    if existing:
        existing.title = title
        return existing

    now = datetime.now(timezone.utc)
    group = TelegramGroup(
        chat_id=chat_id,
        title=title,
        is_approved=False,
        pending_expires_at=now + timedelta(hours=24),
    )
    db.add(group)
    await db.flush()
    await append_audit_log(
        db,
        action="group.pending_added",
        entity_type="telegram_group",
        entity_id=chat_id,
        channel=ChannelSource.TELEGRAM_GROUP,
        payload={"title": title, "expires_at": group.pending_expires_at.isoformat()},
    )
    return group


async def set_acting_signer(
    db: AsyncSession,
    *,
    admin: User,
    principal_user_id: int,
    acting_user_id: int,
    starts_at: datetime,
    ends_at: datetime,
    reason: str,
) -> ActingSignerDelegation:
    """Davlat aka yoki zam yo'qligida vaqtincha imzochi tayinlaydi."""
    if admin.role != UserRole.ADMIN:
        raise UserServiceError("Faqat administrator vaqtincha imzochi tayinlay oladi.")
    if ends_at <= starts_at:
        raise UserServiceError("Tugash vaqti boshlanish vaqtidan keyin bo'lishi kerak.")

    delegation = ActingSignerDelegation(
        principal_user_id=principal_user_id,
        acting_user_id=acting_user_id,
        starts_at=starts_at,
        ends_at=ends_at,
        reason=reason.strip(),
        created_by_user_id=admin.id,
    )
    db.add(delegation)
    await db.flush()
    await append_audit_log(
        db,
        action="signer.acting_assigned",
        entity_type="acting_signer_delegation",
        entity_id=delegation.id,
        channel=ChannelSource.WEB_PWA,
        actor_user_id=admin.id,
        actor_telegram_id=admin.telegram_id,
        payload={
            "principal_user_id": principal_user_id,
            "acting_user_id": acting_user_id,
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "reason": reason.strip(),
        },
    )
    return delegation