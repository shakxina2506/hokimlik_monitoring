import hashlib
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document, DocumentVersion
from app.models.enums import (
    ChannelSource,
    DelayOwner,
    ExpectedDocType,
    SignatureStage,
    TaskStatus,
    UserRole,
)
from app.models.task import Task, TaskSignature, TaskTransition
from app.models.user import ActingSignerDelegation, Direction, User
from app.services.audit_service import append_audit_log
from app.services.delay_engine import compute_return_due_date, evaluate_stage_delay


class WorkflowError(Exception):
    """Biznes-qoidalar buzilganda chiqariladigan xatolik."""


async def generate_next_task_code(db: AsyncSession) -> str:
    max_id = (await db.execute(select(func.max(Task.id)))).scalar_one_or_none() or 0
    return f"T-{max_id + 1:05d}"


async def resolve_effective_signer(
    db: AsyncSession,
    principal_user_id: int,
    now: datetime,
) -> tuple[int, int | None]:
    """
    Agar asosiy imzochi ta'til/safarda bo'lsa va faol o'rinbosar tayinlangan bo'lsa,
    (acting_user_id, principal_user_id) qaytaradi; aks holda (principal_user_id, None).
    """
    stmt = (
        select(ActingSignerDelegation)
        .where(
            ActingSignerDelegation.principal_user_id == principal_user_id,
            ActingSignerDelegation.starts_at <= now,
            ActingSignerDelegation.ends_at >= now,
        )
        .order_by(ActingSignerDelegation.id.desc())
        .limit(1)
    )
    delegation = (await db.execute(stmt)).scalar_one_or_none()
    if delegation:
        return delegation.acting_user_id, principal_user_id
    return principal_user_id, None


async def compute_task_package_sha256(db: AsyncSession, task_id: int) -> str:
    """Topshiriqqa biriktirilgan barcha hujjatlarning oxirgi versiyalari bo'yicha yagona SHA-256 iz."""
    stmt = select(Document).where(Document.task_id == task_id).order_by(Document.id.asc())
    docs = (await db.execute(stmt)).scalars().all()
    hashes: list[str] = []
    for doc in docs:
        ver_stmt = (
            select(DocumentVersion)
            .where(DocumentVersion.document_id == doc.id)
            .order_by(DocumentVersion.version_number.desc())
            .limit(1)
        )
        latest = (await db.execute(ver_stmt)).scalar_one_or_none()
        if latest:
            hashes.append(f"{doc.id}:v{latest.version_number}:{latest.sha256_hash}")
    joined = "|".join(hashes) if hashes else f"NO_DOCS:{task_id}"
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


async def create_task(
    db: AsyncSession,
    *,
    creator: User,
    direction_id: int,
    assignee_user_id: int,
    title: str,
    due_at: datetime,
    channel: ChannelSource,
    description: str | None = None,
    source_group_id: int | None = None,
    telegram_message_id: int | None = None,
    expected_doc_type: ExpectedDocType = ExpectedDocType.ANY_FILE,
    require_live_photo: bool = False,
) -> Task:
    if creator.role not in (UserRole.HOKIM, UserRole.DAVLAT_AKA, UserRole.ZAM):
        raise WorkflowError("Faqat Hokim, Davlat aka yoki Zam topshiriq bera oladi.")

    direction = (await db.execute(select(Direction).where(Direction.id == direction_id))).scalar_one_or_none()
    if not direction or not direction.zam_user_id:
        raise WorkflowError("Yo'nalish topilmadi yoki mas'ul zam biriktirilmagan.")

    if creator.role == UserRole.ZAM and direction.zam_user_id != creator.id:
        raise WorkflowError("Zam faqat o'z yo'nalishida topshiriq bera oladi.")

    davlat = (
        await db.execute(
            select(User).where(User.role == UserRole.DAVLAT_AKA, User.is_active_employee.is_(True)).limit(1)
        )
    ).scalar_one_or_none()
    if not davlat:
        raise WorkflowError("Tizimda yakuniy imzochi (Davlat aka) sozlanmagan.")

    now = datetime.now(timezone.utc)
    task_code = await generate_next_task_code(db)

    task = Task(
        task_code=task_code,
        title=title,
        description=description,
        direction_id=direction.id,
        source_group_id=source_group_id,
        telegram_message_id=telegram_message_id,
        created_by_user_id=creator.id,
        assignee_user_id=assignee_user_id,
        zam_user_id=direction.zam_user_id,
        davlat_user_id=davlat.id,
        is_hokim_task=(creator.role == UserRole.HOKIM),
        require_live_photo=require_live_photo,
        expected_doc_type=expected_doc_type,
        status=TaskStatus.YANGI,
        current_stage_started_at=now,
        due_at=due_at,
        original_due_at=due_at,
    )
    db.add(task)
    await db.flush()

    db.add(
        TaskTransition(
            task_id=task.id,
            from_status=None,
            to_status=TaskStatus.YANGI,
            actor_user_id=creator.id,
            comment="Topshiriq yaratildi",
            delay_owner=DelayOwner.NONE,
            delay_hours=0,
        )
    )
    await append_audit_log(
        db,
        action="task.created",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=creator.id,
        actor_telegram_id=creator.telegram_id,
        payload={"title": title, "assignee_user_id": assignee_user_id, "due_at": due_at.isoformat()},
    )
    return task


async def accept_task(db: AsyncSession, *, task: Task, actor: User, channel: ChannelSource) -> Task:
    if task.assignee_user_id != actor.id:
        raise WorkflowError("Topshiriqni faqat tayinlangan ijrochi qabul qila oladi.")
    if task.status != TaskStatus.YANGI:
        raise WorkflowError("Topshiriq allaqachon qabul qilingan yoki boshqa bosqichda.")

    now = datetime.now(timezone.utc)
    delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task, now)

    task.status = TaskStatus.IJRODA
    task.current_stage_started_at = now

    db.add(
        TaskTransition(
            task_id=task.id,
            from_status=TaskStatus.YANGI,
            to_status=TaskStatus.IJRODA,
            actor_user_id=actor.id,
            comment="Ijrochi qabul qildi",
            delay_owner=delay_owner,
            delay_hours=delay_hours,
        )
    )
    await append_audit_log(
        db,
        action="task.accepted",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=actor.id,
        actor_telegram_id=actor.telegram_id,
        payload={"delay_owner": delay_owner.value, "delay_hours": delay_hours},
    )
    return task


async def submit_task_for_signature(
    db: AsyncSession,
    *,
    task: Task,
    actor: User,
    channel: ChannelSource,
    comment: str | None = None,
) -> Task:
    if task.assignee_user_id != actor.id:
        raise WorkflowError("Faqat mas'ul ijrochi topshiriqni topshira oladi.")
    if task.status not in (TaskStatus.YANGI, TaskStatus.IJRODA, TaskStatus.QAYTARILDI):
        raise WorkflowError("Joriy holatda topshiriqni imzoga yuborib bo'lmaydi.")

    if task.expected_doc_type != ExpectedDocType.NO_DOC_REQUIRED:
        doc_count = (
            await db.execute(select(func.count(Document.id)).where(Document.task_id == task.id))
        ).scalar_one()
        if doc_count == 0:
            raise WorkflowError("Hisobot yuborilmasdan 'Bajarildi' bosib bo'lmaydi: kamida bitta hujjat yuklang.")
    elif not (comment and comment.strip()):
        raise WorkflowError("Hujjat talab qilinmagan topshiriq uchun izoh matni majburiy.")

    now = datetime.now(timezone.utc)
    delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task, now)
    prev_status = task.status

    task.submitted_at = now
    if task.submitted_on_time is None:
        task.submitted_on_time = (now <= task.due_at)
    task.status = TaskStatus.ZAM_IMZOSIDA
    task.current_stage_started_at = now

    db.add(
        TaskTransition(
            task_id=task.id,
            from_status=prev_status,
            to_status=TaskStatus.ZAM_IMZOSIDA,
            actor_user_id=actor.id,
            comment=comment or "Hisobot topshirildi",
            delay_owner=delay_owner,
            delay_hours=delay_hours,
        )
    )
    await append_audit_log(
        db,
        action="task.submitted",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=actor.id,
        actor_telegram_id=actor.telegram_id,
        payload={"submitted_on_time": task.submitted_on_time, "delay_hours": delay_hours},
    )
    return task


async def sign_task(
    db: AsyncSession,
    *,
    task: Task,
    signer: User,
    channel: ChannelSource,
    comment: str | None = None,
) -> Task:
    """Ikki bosqichli imzo zanjiri: 1-bosqich Zam, 2-bosqich Davlat aka."""
    now = datetime.now(timezone.utc)
    package_hash = await compute_task_package_sha256(db, task.id)

    if task.status == TaskStatus.ZAM_IMZOSIDA:
        expected_id, acting_for_id = await resolve_effective_signer(db, task.zam_user_id, now)
        if signer.id != expected_id:
            raise WorkflowError("Bu topshiriqni faqat mas'ul Zam (yoki uning vaqtincha o'rinbosari) imzolay oladi.")

        delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task, now)
        task.zam_signed_at = now
        task.zam_signed_by_id = signer.id
        task.status = TaskStatus.DAVLAT_IMZOSIDA
        task.current_stage_started_at = now

        db.add(
            TaskSignature(
                task_id=task.id,
                signer_user_id=signer.id,
                acting_for_user_id=acting_for_id,
                stage=SignatureStage.ZAM_FIRST,
                signed_at=now,
                content_sha256=package_hash,
            )
        )
        db.add(
            TaskTransition(
                task_id=task.id,
                from_status=TaskStatus.ZAM_IMZOSIDA,
                to_status=TaskStatus.DAVLAT_IMZOSIDA,
                actor_user_id=signer.id,
                comment=comment or "Zam imzoladi",
                delay_owner=delay_owner,
                delay_hours=delay_hours,
            )
        )
        await append_audit_log(
            db,
            action="task.signed_zam",
            entity_type="task",
            entity_id=task.task_code,
            channel=channel,
            actor_user_id=signer.id,
            actor_telegram_id=signer.telegram_id,
            payload={"acting_for_user_id": acting_for_id, "sha256": package_hash, "delay_hours": delay_hours},
        )
        return task

    if task.status == TaskStatus.DAVLAT_IMZOSIDA:
        if not task.zam_signed_at:
            raise WorkflowError("Avval mas'ul Zam imzolashi shart.")
        expected_id, acting_for_id = await resolve_effective_signer(db, task.davlat_user_id, now)
        if signer.id != expected_id:
            raise WorkflowError("Yakuniy imzoni faqat Davlat aka (yoki vaqtincha o'rinbosari) qo'ya oladi.")

        delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task, now)
        task.davlat_signed_at = now
        task.davlat_signed_by_id = signer.id
        task.status = TaskStatus.BAJARILDI
        task.completed_at = now
        task.current_stage_started_at = now

        db.add(
            TaskSignature(
                task_id=task.id,
                signer_user_id=signer.id,
                acting_for_user_id=acting_for_id,
                stage=SignatureStage.DAVLAT_FINAL,
                signed_at=now,
                content_sha256=package_hash,
            )
        )
        db.add(
            TaskTransition(
                task_id=task.id,
                from_status=TaskStatus.DAVLAT_IMZOSIDA,
                to_status=TaskStatus.BAJARILDI,
                actor_user_id=signer.id,
                comment=comment or "Davlat aka yakuniy imzoni qo'ydi",
                delay_owner=delay_owner,
                delay_hours=delay_hours,
            )
        )
        await append_audit_log(
            db,
            action="task.signed_davlat_completed",
            entity_type="task",
            entity_id=task.task_code,
            channel=channel,
            actor_user_id=signer.id,
            actor_telegram_id=signer.telegram_id,
            payload={"acting_for_user_id": acting_for_id, "sha256": package_hash, "delay_hours": delay_hours},
        )
        return task

    raise WorkflowError("Topshiriq hozir imzo kutish bosqichida emas.")


async def return_task(
    db: AsyncSession,
    *,
    task: Task,
    signer: User,
    reason: str,
    channel: ChannelSource,
) -> Task:
    """Zam yoki Davlat aka sababini yozib qaytaradi; ijrochiga yangi adolatli muddat beriladi."""
    if not reason or not reason.strip():
        raise WorkflowError("Topshiriqni sababsiz qaytarib bo'lmaydi.")

    now = datetime.now(timezone.utc)
    if task.status == TaskStatus.ZAM_IMZOSIDA:
        expected_id, _ = await resolve_effective_signer(db, task.zam_user_id, now)
    elif task.status == TaskStatus.DAVLAT_IMZOSIDA:
        expected_id, _ = await resolve_effective_signer(db, task.davlat_user_id, now)
    else:
        raise WorkflowError("Topshiriq faqat imzo bosqichida qaytarilishi mumkin.")

    if signer.id != expected_id:
        raise WorkflowError("Sizda bu topshiriqni qaytarish huquqi yo'q.")

    delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task, now)
    prev_status = task.status

    # Oldingi imzolar bekor (invalidated) qilinadi, lekin tarixda saqlanib qoladi
    sigs = (await db.execute(select(TaskSignature).where(TaskSignature.task_id == task.id))).scalars().all()
    for s in sigs:
        s.is_invalidated = True

    task.zam_signed_at = None
    task.zam_signed_by_id = None
    task.davlat_signed_at = None
    task.davlat_signed_by_id = None
    task.due_at = await compute_return_due_date(db, task.original_due_at, now)
    task.status = TaskStatus.QAYTARILDI
    task.current_stage_started_at = now

    db.add(
        TaskTransition(
            task_id=task.id,
            from_status=prev_status,
            to_status=TaskStatus.QAYTARILDI,
            actor_user_id=signer.id,
            comment=reason.strip(),
            delay_owner=delay_owner,
            delay_hours=delay_hours,
        )
    )
    await append_audit_log(
        db,
        action="task.returned",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=signer.id,
        actor_telegram_id=signer.telegram_id,
        payload={"reason": reason.strip(), "new_due_at": task.due_at.isoformat()},
    )
    return task


async def cancel_task(
    db: AsyncSession,
    *,
    task: Task,
    actor: User,
    reason: str,
    channel: ChannelSource,
) -> Task:
    """Topshiriq o'chirilmaydi — faqat Hokim yoki Davlat aka sababi bilan bekor qiladi."""
    if actor.role not in (UserRole.HOKIM, UserRole.DAVLAT_AKA):
        raise WorkflowError("Topshiriqni faqat Hokim yoki Davlat aka bekor qila oladi.")
    if not reason or not reason.strip():
        raise WorkflowError("Bekor qilish sababi majburiy.")
    if task.status in (TaskStatus.BAJARILDI, TaskStatus.BEKOR_QILINDI):
        raise WorkflowError("Bajarilgan yoki allaqachon bekor qilingan topshiriqni bekor qilib bo'lmaydi.")

    prev_status = task.status
    task.status = TaskStatus.BEKOR_QILINDI
    task.cancel_reason = reason.strip()
    task.current_stage_started_at = datetime.now(timezone.utc)

    db.add(
        TaskTransition(
            task_id=task.id,
            from_status=prev_status,
            to_status=TaskStatus.BEKOR_QILINDI,
            actor_user_id=actor.id,
            comment=reason.strip(),
            delay_owner=DelayOwner.NONE,
            delay_hours=0,
        )
    )
    await append_audit_log(
        db,
        action="task.cancelled",
        entity_type="task",
        entity_id=task.task_code,
        channel=channel,
        actor_user_id=actor.id,
        actor_telegram_id=actor.telegram_id,
        payload={"reason": reason.strip()},
    )
    return task