from datetime import datetime, timedelta, timezone
from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message
from sqlalchemy import select

from app.core.config import get_settings
from app.bot.keyboards import (
    confirm_sign_keyboard,
    executor_task_keyboard,
    phone_share_keyboard,
    signer_task_keyboard,
)
from app.db.session import AsyncSessionLocal
from app.models.enums import ChannelSource, RegistrationStatus, TaskStatus, UserRole
from app.models.task import Task
from app.models.user import TelegramGroup, User
from app.services.audit_service import append_audit_log
from app.services.delay_engine import evaluate_stage_delay
from app.services.user_service import UserServiceError, register_pending_group, register_pending_telegram_user
from app.services.workflow_service import (
    WorkflowError,
    accept_task,
    create_task,
    return_task,
    sign_task,
    submit_task_for_signature,
)

router = Router()
settings = get_settings()


class TaskWizardStates(StatesGroup):
    waiting_title = State()
    waiting_assignee_id = State()
    waiting_direction_id = State()
    waiting_return_reason = State()


async def _get_active_user_by_tg(tg_id: int) -> User | None:
    async with AsyncSessionLocal() as db:
        stmt = select(User).where(
            User.telegram_id == tg_id,
            User.is_active_employee.is_(True),
            User.status == RegistrationStatus.ACTIVE,
        )
        return (await db.execute(stmt)).scalar_one_or_none()


@router.my_chat_member()
async def on_bot_group_membership(event: ChatMemberUpdated) -> None:
    if event.chat.type not in ("group", "supergroup"):
        return
    new_status = event.new_chat_member.status
    if new_status in ("administrator", "member"):
        async with AsyncSessionLocal() as db:
            await register_pending_group(
                db,
                chat_id=event.chat.id,
                title=event.chat.title or f"Group {event.chat.id}",
            )
            await db.commit()


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if not message.from_user:
        return
    user = await _get_active_user_by_tg(message.from_user.id)
    if user:
        await message.answer(
            f"Assalomu alaykum, {user.full_name}!\n"
            f"Roli: <b>{user.role.value}</b>\n"
            f"Buyruqlar: /topshiriq, /mening, /imzo, /hisobot, /muddati_otgan, /panel"
        )
        return

    await message.answer(
        "Tizimdan foydalanish uchun pastdagi tugma orqali telefon raqamingizni ulashing:",
        reply_markup=phone_share_keyboard(),
    )


@router.message(F.contact)
async def on_contact_shared(message: Message) -> None:
    if not message.from_user or not message.contact:
        return
    if message.contact.user_id and message.contact.user_id != message.from_user.id:
        await message.answer("Iltimos, faqat o‘zingizning telefon raqamingizni ulashing.")
        return

    async with AsyncSessionLocal() as db:
        try:
            user = await register_pending_telegram_user(
                db,
                telegram_id=message.from_user.id,
                phone_number=message.contact.phone_number,
                full_name=message.from_user.full_name,
            )
            await db.commit()
        except UserServiceError as exc:
            await db.rollback()
            await message.answer(f"Kirish rad etildi: {exc}")
            return

    if user.status == RegistrationStatus.ACTIVE:
        await message.answer(f"Tasdiqlandi! Xush kelibsiz, {user.full_name} ({user.role.value}).")
    else:
        await message.answer(
            "Ma'lumotlaringiz 'tasdiq kutilmoqda' holatida saqlandi. "
            "Administrator ro'yxatdagi raqamingizni tasdiqlagach tizim faollashadi."
        )


@router.message(Command("yordam"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "<b>Hokimlik monitoring bot buyruqlari:</b>\n"
        "/start — ro'yxatdan o'tish va tekshirish\n"
        "/topshiriq — yangi topshiriq berish (Hokim, Davlat aka, Zam)\n"
        "/mening — menga biriktirilgan topshiriqlar (Ijrochi)\n"
        "/imzo — imzo kutayotgan topshiriqlar (Zam, Davlat aka)\n"
        "/hisobot — umumiy holat hisoboti\n"
        "/muddati_otgan — kechikkan topshiriqlar\n"
        "/panel — veb-panel / Mini App\n"
        "/bekor — joriy amalni to'xtatish"
    )


@router.message(Command("bekor"))
async def cmd_cancel_wizard(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Joriy amal bekor qilindi.")


@router.message(Command("topshiriq"))
async def cmd_new_task(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    user = await _get_active_user_by_tg(message.from_user.id)
    if not user or user.role not in (UserRole.HOKIM, UserRole.DAVLAT_AKA, UserRole.ZAM):
        await message.answer("Sizda topshiriq berish huquqi yo'q.")
        return

    await state.set_state(TaskWizardStates.waiting_direction_id)
    await state.update_data(creator_id=user.id)
    await message.answer("Yo'nalish ID raqamini kiriting (masalan: 1):")


@router.message(TaskWizardStates.waiting_direction_id)
async def wizard_direction(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip().isdigit():
        await message.answer("Iltimos, faqat raqam kiriting (masalan: 1).")
        return
    await state.update_data(direction_id=int(message.text.strip()))
    await state.set_state(TaskWizardStates.waiting_assignee_id)
    await message.answer("Ijrochi foydalanuvchi ID raqamini kiriting:")


@router.message(TaskWizardStates.waiting_assignee_id)
async def wizard_assignee(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip().isdigit():
        await message.answer("Iltimos, ijrochi ID raqamini kiriting.")
        return
    await state.update_data(assignee_user_id=int(message.text.strip()))
    await state.set_state(TaskWizardStates.waiting_title)
    await message.answer("Topshiriq matnini kiriting:")


@router.message(TaskWizardStates.waiting_title)
async def wizard_title(message: Message, state: FSMContext) -> None:
    if not message.from_user or not message.text or len(message.text.strip()) < 3:
        await message.answer("Topshiriq matni kamida 3 ta belgidan iborat bo'lsin.")
        return

    data = await state.get_data()
    await state.clear()

    async with AsyncSessionLocal() as db:
        creator = (await db.execute(select(User).where(User.id == data["creator_id"]))).scalar_one()
        try:
            task = await create_task(
                db,
                creator=creator,
                direction_id=data["direction_id"],
                assignee_user_id=data["assignee_user_id"],
                title=message.text.strip(),
                due_at=datetime.now(timezone.utc) + timedelta(days=2),
                channel=ChannelSource.TELEGRAM_DM,
            )
            await db.commit()
        except WorkflowError as exc:
            await db.rollback()
            await message.answer(f"Xatolik: {exc}")
            return

    await message.answer(
        f"✅ Topshiriq yaratildi: <b>{task.task_code}</b>\n"
        f"Holati: {task.status.value} (avval Zam, keyin Davlat aka imzolaydi).",
        reply_markup=executor_task_keyboard(task.task_code),
    )


@router.message(Command("mening"))
async def cmd_my_tasks(message: Message) -> None:
    if not message.from_user:
        return
    user = await _get_active_user_by_tg(message.from_user.id)
    if not user:
        await message.answer("Avval /start orqali ro'yxatdan o'ting.")
        return

    async with AsyncSessionLocal() as db:
        tasks = (
            await db.execute(
                select(Task)
                .where(Task.assignee_user_id == user.id, Task.status != TaskStatus.BEKOR_QILINDI)
                .order_by(Task.is_hokim_task.desc(), Task.id.desc())
                .limit(15)
            )
        ).scalars().all()

    if not tasks:
        await message.answer("Sizga biriktirilgan faol topshiriqlar topilmadi.")
        return

    for t in tasks:
        await message.answer(
            f"<b>{t.task_code}</b> — {t.title}\nHolat: <code>{t.status.value}</code>",
            reply_markup=executor_task_keyboard(t.task_code),
        )


@router.message(Command("imzo"))
async def cmd_sign_queue(message: Message) -> None:
    if not message.from_user:
        return
    user = await _get_active_user_by_tg(message.from_user.id)
    if not user or user.role not in (UserRole.ZAM, UserRole.DAVLAT_AKA, UserRole.HOKIM):
        await message.answer("Sizda imzo navbati mavjud emas.")
        return

    async with AsyncSessionLocal() as db:
        if user.role == UserRole.ZAM:
            stmt = (
                select(Task)
                .where(Task.status == TaskStatus.ZAM_IMZOSIDA, Task.zam_user_id == user.id)
                .order_by(Task.current_stage_started_at.asc())
                .limit(15)
            )
        else:
            stmt = (
                select(Task)
                .where(Task.status == TaskStatus.DAVLAT_IMZOSIDA)
                .order_by(Task.current_stage_started_at.asc())
                .limit(15)
            )
        tasks = (await db.execute(stmt)).scalars().all()

    if not tasks:
        await message.answer("Hozircha imzo kutayotgan topshiriqlar yo'q.")
        return

    for t in tasks:
        await message.answer(
            f"✍️ <b>{t.task_code}</b> — {t.title}\nBosqich: <code>{t.status.value}</code>",
            reply_markup=signer_task_keyboard(t.task_code),
        )


@router.message(Command("hisobot"))
async def cmd_report(message: Message) -> None:
    async with AsyncSessionLocal() as db:
        tasks = (await db.execute(select(Task))).scalars().all()
        total = len(tasks)
        done = sum(1 for t in tasks if t.status == TaskStatus.BAJARILDI)
        awaiting = sum(1 for t in tasks if t.status in (TaskStatus.ZAM_IMZOSIDA, TaskStatus.DAVLAT_IMZOSIDA))
        active_work = sum(1 for t in tasks if t.status in (TaskStatus.YANGI, TaskStatus.IJRODA, TaskStatus.QAYTARILDI))

    await message.answer(
        f"📊 <b>Umumiy monitoring hisoboti:</b>\n"
        f"• Jami topshiriqlar: <b>{total}</b>\n"
        f"• Bajarildi (2 imzo bilan): <b>{done}</b>\n"
        f"• Imzo kutmoqda: <b>{awaiting}</b>\n"
        f"• Ijroda / yangi / qaytarilgan: <b>{active_work}</b>"
    )


@router.message(Command("muddati_otgan"))
async def cmd_overdue(message: Message) -> None:
    lines: list[str] = []
    async with AsyncSessionLocal() as db:
        tasks = (
            await db.execute(
                select(Task).where(Task.status.notin_([TaskStatus.BAJARILDI, TaskStatus.BEKOR_QILINDI]))
            )
        ).scalars().all()
        for t in tasks:
            owner, hours, _ = await evaluate_stage_delay(db, t)
            if hours > 0:
                lines.append(f"• <b>{t.task_code}</b> ({owner.value}, +{hours} soat) — {t.title[:60]}")

    if not lines:
        await message.answer("Muddati o'tgan yoki imzosi kechikkan topshiriqlar yo'q.")
        return
    await message.answer("⏰ <b>Kechikkan topshiriqlar:</b>\n" + "\n".join(lines[:25]))


@router.callback_query(F.data.startswith("accept:"))
async def cb_accept(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.data:
        return
    task_code = callback.data.split(":", 1)[1]
    actor = await _get_active_user_by_tg(callback.from_user.id)
    if not actor:
        await callback.answer("Faol foydalanuvchi topilmadi.", show_alert=True)
        return

    async with AsyncSessionLocal() as db:
        task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
        if not task:
            await callback.answer("Topshiriq topilmadi.", show_alert=True)
            return
        try:
            await accept_task(db, task=task, actor=actor, channel=ChannelSource.TELEGRAM_DM)
            await db.commit()
        except WorkflowError as exc:
            await db.rollback()
            await callback.answer(str(exc), show_alert=True)
            return

    await callback.answer("Qabul qilindi!")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=executor_task_keyboard(task_code))


@router.callback_query(F.data.startswith("submit:"))
async def cb_submit(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.data:
        return
    task_code = callback.data.split(":", 1)[1]
    actor = await _get_active_user_by_tg(callback.from_user.id)
    if not actor:
        await callback.answer("Faol foydalanuvchi topilmadi.", show_alert=True)
        return

    async with AsyncSessionLocal() as db:
        task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
        if not task:
            await callback.answer("Topshiriq topilmadi.", show_alert=True)
            return
        try:
            await submit_task_for_signature(
                db,
                task=task,
                actor=actor,
                channel=ChannelSource.TELEGRAM_DM,
                comment="Telegram orqali topshirildi",
            )
            await db.commit()
        except WorkflowError as exc:
            await db.rollback()
            await callback.answer(str(exc), show_alert=True)
            return

    await callback.answer("Zam imzosiga yuborildi!")


@router.callback_query(F.data.startswith("sign_ask:"))
async def cb_sign_ask(callback: CallbackQuery) -> None:
    if not callback.data or not callback.message:
        return
    task_code = callback.data.split(":", 1)[1]
    await callback.message.answer(
        f"<b>{task_code}</b> ni imzolaysizmi?",
        reply_markup=confirm_sign_keyboard(task_code),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("sign_no:"))
async def cb_sign_no(callback: CallbackQuery) -> None:
    if callback.message:
        await callback.message.delete()
    await callback.answer("Imzolash bekor qilindi.")


@router.callback_query(F.data.startswith("sign_yes:"))
async def cb_sign_yes(callback: CallbackQuery) -> None:
    if not callback.from_user or not callback.data:
        return
    task_code = callback.data.split(":", 1)[1]
    signer = await _get_active_user_by_tg(callback.from_user.id)
    if not signer:
        await callback.answer("Huquq tasdiqlanmadi.", show_alert=True)
        return

    async with AsyncSessionLocal() as db:
        task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
        if not task:
            await callback.answer("Topshiriq topilmadi.", show_alert=True)
            return
        try:
            updated = await sign_task(db, task=task, signer=signer, channel=ChannelSource.TELEGRAM_DM)
            await db.commit()
        except WorkflowError as exc:
            await db.rollback()
            await callback.answer(str(exc), show_alert=True)
            return

    msg = "Imzo qabul qilindi."
    if updated.status == TaskStatus.BAJARILDI:
        msg = f"{task_code} ikkala imzo bilan yakunlandi ('bajarildi')."
    await callback.answer(msg, show_alert=True)
    if callback.message:
        await callback.message.edit_text(f"✅ <b>{task_code}</b>: {msg}")


@router.callback_query(F.data.startswith("return_ask:"))
async def cb_return_ask(callback: CallbackQuery, state: FSMContext) -> None:
    if not callback.data or not callback.message:
        return
    task_code = callback.data.split(":", 1)[1]
    await state.set_state(TaskWizardStates.waiting_return_reason)
    await state.update_data(return_task_code=task_code)
    await callback.message.answer(f"<b>{task_code}</b> nega qaytarilayotganini yozing (sabab majburiy):")
    await callback.answer()


@router.message(TaskWizardStates.waiting_return_reason)
async def wizard_return_reason(message: Message, state: FSMContext) -> None:
    if not message.from_user or not message.text or len(message.text.strip()) < 2:
        await message.answer("Iltimos, qaytarish sababini aniq yozing.")
        return

    signer = await _get_active_user_by_tg(message.from_user.id)
    if not signer:
        await message.answer("Faol foydalanuvchi topilmadi.")
        return

    data = await state.get_data()
    task_code = data.get("return_task_code")
    await state.clear()

    async with AsyncSessionLocal() as db:
        task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
        if not task:
            await message.answer("Topshiriq topilmadi.")
            return
        try:
            updated = await return_task(
                db,
                task=task,
                signer=signer,
                reason=message.text.strip(),
                channel=ChannelSource.TELEGRAM_DM,
            )
            await db.commit()
        except WorkflowError as exc:
            await db.rollback()
            await message.answer(f"Xatolik: {exc}")
            return

    await message.answer(
        f"↩️ <b>{updated.task_code}</b> qaytarildi.\n"
        f"Yangi muddat: <code>{updated.due_at.astimezone(settings.tz).strftime('%d.%m.%Y %H:%M')}</code>"
    )


@router.message(F.chat.type.in_({"group", "supergroup"}))
async def on_group_message_guard(message: Message) -> None:
    """Ro'yxatga olinmagan guruh yoki ro'yxatda yo'q foydalanuvchi harakatini nazorat qiladi."""
    if not message.from_user:
        return
    async with AsyncSessionLocal() as db:
        grp = (await db.execute(select(TelegramGroup).where(TelegramGroup.chat_id == message.chat.id))).scalar_one_or_none()
        if not grp or not grp.is_approved:
            return

        sender = (
            await db.execute(
                select(User).where(
                    User.telegram_id == message.from_user.id,
                    User.is_active_employee.is_(True),
                    User.status == RegistrationStatus.ACTIVE,
                )
            )
        ).scalar_one_or_none()
        if not sender:
            await append_audit_log(
                db,
                action="security.unauthorized_group_sender",
                entity_type="telegram_group",
                entity_id=message.chat.id,
                channel=ChannelSource.TELEGRAM_GROUP,
                actor_telegram_id=message.from_user.id,
                payload={"group_title": message.chat.title},
            )
            await db.commit()