import asyncio
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from app.bot.handlers import router as bot_router
from app.core.config import get_settings
from app.db.session import AsyncSessionLocal
from app.models.enums import TaskStatus, UserRole
from app.models.task import Task
from app.models.user import User

settings = get_settings()


async def send_morning_hokim_report(bot: Bot) -> None:
    async with AsyncSessionLocal() as db:
        hokim = (
            await db.execute(
                select(User).where(User.role == UserRole.HOKIM, User.is_active_employee.is_(True)).limit(1)
            )
        ).scalar_one_or_none()
        if not hokim or not hokim.telegram_id:
            return

        tasks = (await db.execute(select(Task))).scalars().all()
        done_count = sum(1 for t in tasks if t.status == TaskStatus.BAJARILDI)
        awaiting_sign = sum(
            1 for t in tasks if t.status in (TaskStatus.ZAM_IMZOSIDA, TaskStatus.DAVLAT_IMZOSIDA)
        )

    text = (
        "🌅 <b>08:00 Ertalabki monitoring hisoboti</b>\n"
        f"• Jami 'Bajarildi' (2 imzo bilan): <b>{done_count}</b>\n"
        f"• Imzo kutayotganlar: <b>{awaiting_sign}</b>"
    )
    await bot.send_message(chat_id=hokim.telegram_id, text=text)


async def run_bot() -> None:
    if not settings.BOT_TOKEN:
        raise RuntimeError(".env faylida BOT_TOKEN kiritilmagan.")

    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(bot_router)

    scheduler = AsyncIOScheduler(timezone=settings.tz)
    scheduler.add_job(send_morning_hokim_report, "cron", hour=8, minute=0, args=[bot])
    scheduler.start()

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run_bot())