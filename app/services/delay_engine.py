import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.enums import DelayOwner, TaskStatus
from app.models.task import Task, WorkCalendarDay

settings = get_settings()


def _to_utc(dt: datetime | None) -> datetime | None:
    """Sanani xavfsiz ravishda UTC (offset-aware) formatga o'tkazadi."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_local(dt: datetime) -> datetime:
    """Sanani avval UTC ga, keyin loyiha vaqt mintaqasiga o'tkazadi."""
    utc_dt = _to_utc(dt)
    assert utc_dt is not None
    return utc_dt.astimezone(settings.tz)


async def is_working_day(db: AsyncSession, dt_local: datetime) -> bool:
    """Taqvim bo'yicha ish kunini aniqlaydi (yakshanba dam olish, bayramlar DBdan)."""
    date_iso = dt_local.strftime("%Y-%m-%d")
    stmt = select(WorkCalendarDay).where(WorkCalendarDay.date_iso == date_iso)
    custom = (await db.execute(stmt)).scalar_one_or_none()
    if custom is not None:
        return custom.is_working_day
    # Standart: dushanba-shanba ish kuni (0..5), yakshanba (6) dam olish
    return dt_local.weekday() < 6


async def add_business_days(db: AsyncSession, start_dt: datetime, business_days: int) -> datetime:
    """Berilgan vaqtga N ta ish kunini qo'shadi (Toshkent vaqti bo'yicha)."""
    local_dt = _to_local(start_dt)
    added = 0
    cursor = local_dt
    while added < business_days:
        cursor = cursor + timedelta(days=1)
        if await is_working_day(db, cursor):
            added += 1
    utc_cursor = _to_utc(cursor)
    assert utc_cursor is not None
    return utc_cursor


async def compute_return_due_date(
    db: AsyncSession,
    original_due_at: datetime,
    returned_at: datetime,
) -> datetime:
    """Qaytarilganda yangi muddat: max(asl muddat, qaytarilgan vaqt + 1 ish kuni)."""
    orig_utc = _to_utc(original_due_at)
    ret_utc = _to_utc(returned_at)
    assert orig_utc is not None and ret_utc is not None
    plus_one_business = await add_business_days(db, ret_utc, settings.SIGNER_SLA_BUSINESS_DAYS)
    return max(orig_utc, plus_one_business)


async def evaluate_stage_delay(
    db: AsyncSession,
    task: Task,
    at_time: datetime | None = None,
) -> tuple[DelayOwner, int, datetime]:
    """
    Topshiriqning joriy bosqichida kechikish bor-yo'qligini va kim sababli ekanini hisoblaydi.
    Qaytaradi: (delay_owner, delay_hours, stage_deadline_utc)
    """
    now_raw = at_time or datetime.now(timezone.utc)
    now = _to_utc(now_raw)
    assert now is not None

    stage_start = _to_utc(task.current_stage_started_at) or now
    due_utc = _to_utc(task.due_at) or now

    if task.status == TaskStatus.YANGI:
        deadline = stage_start + timedelta(hours=settings.NEW_TASK_ACCEPT_SLA_HOURS)
        if now > deadline:
            hours = math.ceil((now - deadline).total_seconds() / 3600)
            return DelayOwner.IJROCHI, hours, deadline
        return DelayOwner.NONE, 0, deadline

    if task.status in (TaskStatus.IJRODA, TaskStatus.QAYTARILDI):
        deadline = due_utc
        if now > deadline:
            hours = math.ceil((now - deadline).total_seconds() / 3600)
            return DelayOwner.IJROCHI, hours, deadline
        return DelayOwner.NONE, 0, deadline

    if task.status == TaskStatus.ZAM_IMZOSIDA:
        deadline = await add_business_days(
            db,
            stage_start,
            settings.SIGNER_SLA_BUSINESS_DAYS,
        )
        if now > deadline:
            hours = math.ceil((now - deadline).total_seconds() / 3600)
            return DelayOwner.ZAM, hours, deadline
        return DelayOwner.NONE, 0, deadline

    if task.status == TaskStatus.DAVLAT_IMZOSIDA:
        deadline = await add_business_days(
            db,
            stage_start,
            settings.SIGNER_SLA_BUSINESS_DAYS,
        )
        if now > deadline:
            hours = math.ceil((now - deadline).total_seconds() / 3600)
            return DelayOwner.DAVLAT_AKA, hours, deadline
        return DelayOwner.NONE, 0, deadline

    return DelayOwner.NONE, 0, due_utc