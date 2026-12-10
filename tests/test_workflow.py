from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.base import Base
from app.models.enums import ChannelSource, ExpectedDocType, RegistrationStatus, TaskStatus, UserRole
from app.models.user import Direction, User
from app.services.audit_service import verify_audit_chain
from app.services.document_service import save_document_version
from app.services.workflow_service import (
    WorkflowError,
    accept_task,
    create_task,
    return_task,
    sign_task,
    submit_task_for_signature,
)


@pytest.mark.asyncio
async def test_two_stage_signature_and_reupload_rule(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(engine, expire_on_commit=False)
    async with SessionLocal() as db:  # type: AsyncSession
        hokim = User(
            telegram_id=1001,
            phone_number="+998901000001",
            full_name="Tuman Hokimi",
            role=UserRole.HOKIM,
            status=RegistrationStatus.ACTIVE,
        )
        davlat = User(
            telegram_id=1002,
            phone_number="+998901000002",
            full_name="Miradizov Davlat",
            role=UserRole.DAVLAT_AKA,
            status=RegistrationStatus.ACTIVE,
        )
        zam = User(
            telegram_id=1003,
            phone_number="+998901000003",
            full_name="Husenov Sanjar",
            role=UserRole.ZAM,
            status=RegistrationStatus.ACTIVE,
        )
        ijrochi = User(
            telegram_id=1004,
            phone_number="+998901000004",
            full_name="Karimov Anvar",
            role=UserRole.IJROCHI,
            status=RegistrationStatus.ACTIVE,
        )
        db.add_all([hokim, davlat, zam, ijrochi])
        await db.flush()

        direction = Direction(code="MOLIYA", name="Moliya va iqtisodiyot", zam_user_id=zam.id)
        db.add(direction)
        await db.flush()

        task = await create_task(
            db,
            creator=hokim,
            direction_id=direction.id,
            assignee_user_id=ijrochi.id,
            title="Mahalla bo'yicha hisobot topshirish",
            due_at=datetime.now(timezone.utc) + timedelta(days=2),
            expected_doc_type=ExpectedDocType.ANY_FILE,
            channel=ChannelSource.WEB_PWA,
        )
        assert task.status == TaskStatus.YANGI
        assert task.is_hokim_task is True

        await accept_task(db, task=task, actor=ijrochi, channel=ChannelSource.WEB_PWA)
        assert task.status == TaskStatus.IJRODA

        # Hisobotsiz topshirish mumkin emas
        with pytest.raises(WorkflowError):
            await submit_task_for_signature(db, task=task, actor=ijrochi, channel=ChannelSource.WEB_PWA)

        # Hujjat yuklash va topshirish
        doc_ver = await save_document_version(
            db,
            uploader=ijrochi,
            filename="hisobot.pdf",
            mime_type="application/pdf",
            raw_bytes=b"%PDF-1.4 test content",
            channel=ChannelSource.WEB_PWA,
            task=task,
        )
        assert doc_ver.version_number == 1

        await submit_task_for_signature(db, task=task, actor=ijrochi, channel=ChannelSource.WEB_PWA)
        assert task.status == TaskStatus.ZAM_IMZOSIDA

        # 1-imzo: Zam imzolaydi -> hali BAJARILDI emas, Davlat aka imzosida
        await sign_task(db, task=task, signer=zam, channel=ChannelSource.WEB_PWA)
        assert task.status == TaskStatus.DAVLAT_IMZOSIDA

        # 2-imzo: Davlat aka imzolaydi -> endi BAJARILDI
        await sign_task(db, task=task, signer=davlat, channel=ChannelSource.WEB_PWA)
        assert task.status == TaskStatus.BAJARILDI

        # Imzodan keyin yangi fayl yuklansa -> qayta imzoga yuboriladi
        await save_document_version(
            db,
            uploader=ijrochi,
            filename="hisobot_v2.pdf",
            mime_type="application/pdf",
            raw_bytes=b"%PDF-1.4 updated content v2",
            channel=ChannelSource.WEB_PWA,
            task=task,
        )
        assert task.status == TaskStatus.ZAM_IMZOSIDA

        # Sababsiz qaytarish taqiqlangan
        with pytest.raises(WorkflowError):
            await return_task(db, task=task, signer=zam, reason="   ", channel=ChannelSource.WEB_PWA)

        # Sabab bilan qaytarish
        await return_task(db, task=task, signer=zam, reason="Jadval to'liq emas", channel=ChannelSource.WEB_PWA)
        assert task.status == TaskStatus.QAYTARILDI

        # Jurnal zanjiri butunligi tekshiruvi
        is_valid, broken_seq = await verify_audit_chain(db)
        assert is_valid is True
        assert broken_seq is None

    await engine.dispose()