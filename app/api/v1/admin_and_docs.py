import io
from datetime import datetime
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import Response
from openpyxl import load_workbook
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.models.document import Document, DocumentVersion
from app.models.enums import ChannelSource, RegistrationStatus, UserRole
from app.models.task import Task
from app.models.user import Direction, TelegramGroup, User
from app.services.audit_service import append_audit_log
from app.services.document_service import DocumentSecurityError, decrypt_bytes, save_document_version
from app.services.extension_service import (
    DeadlineExtensionRequest,
    ExtensionError,
    add_zam_extension_comment,
    decide_deadline_extension,
    request_deadline_extension,
)
from app.services.unsorted_service import UnsortedError, assign_unsorted_document_to_task
from app.services.user_service import (
    UserServiceError,
    approve_user_registration,
    normalize_phone,
    set_acting_signer,
)

router = APIRouter(tags=["Admin, Users, Extensions & Documents"])


class UserApproveRequest(BaseModel):
    admin_id: int
    role: UserRole
    expected_phone: str
    direction_id: int | None = None
    position: str | None = None
    mahalla_name: str | None = None


class GroupApproveRequest(BaseModel):
    admin_id: int
    group_type: str = "zam_group"
    direction_id: int | None = None
    mahalla_name: str | None = None


class DelegationCreateRequest(BaseModel):
    admin_id: int
    principal_user_id: int
    acting_user_id: int
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(..., min_length=2)


class ExtensionCreateRequest(BaseModel):
    requester_id: int
    new_due_at: datetime
    reason: str = Field(..., min_length=2)
    channel: ChannelSource = ChannelSource.WEB_PWA


class ExtensionZamCommentRequest(BaseModel):
    zam_id: int
    comment: str = Field(..., min_length=2)
    channel: ChannelSource = ChannelSource.WEB_PWA


class ExtensionDecideRequest(BaseModel):
    davlat_id: int
    approve: bool
    channel: ChannelSource = ChannelSource.WEB_PWA


async def _get_user(db: AsyncSession, user_id: int) -> User:
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Foydalanuvchi topilmadi")
    return user


# --- Foydalanuvchilar va Excel import ---

@router.get("/users")
async def list_users(db: AsyncSession = Depends(get_db_session)) -> list[dict]:
    users = (await db.execute(select(User).order_by(User.id.asc()))).scalars().all()
    return [
        {
            "id": u.id,
            "telegram_id": u.telegram_id,
            "phone_number": u.phone_number,
            "full_name": u.full_name,
            "position": u.position,
            "mahalla_name": u.mahalla_name,
            "role": u.role.value,
            "status": u.status.value,
            "direction_id": u.direction_id,
            "is_active_employee": u.is_active_employee,
        }
        for u in users
    ]


@router.post("/users/{user_id}/approve")
async def api_approve_user(
    user_id: int,
    payload: UserApproveRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    admin = await _get_user(db, payload.admin_id)
    try:
        user = await approve_user_registration(
            db,
            admin=admin,
            target_user_id=user_id,
            role=payload.role,
            expected_phone=payload.expected_phone,
            direction_id=payload.direction_id,
            position=payload.position,
            mahalla_name=payload.mahalla_name,
        )
        return {"id": user.id, "status": user.status.value, "role": user.role.value}
    except UserServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/users/import-excel")
async def import_executors_excel(
    admin_id: int = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Excel shablon ustunlari: F.I.Sh., lavozim, yo'nalish kodi, mahalla, telefon."""
    admin = await _get_user(db, admin_id)
    if admin.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Faqat administrator yuklay oladi")

    content = await file.read()
    wb = load_workbook(io.BytesIO(content), read_only=True)
    ws = wb.active

    directions = {
        d.code.upper(): d.id
        for d in (await db.execute(select(Direction))).scalars().all()
    }
    created_count = 0
    for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if idx == 1 or not row or not row[0] or not row[4]:
            continue
        full_name = str(row[0]).strip()
        position = str(row[1]).strip() if row[1] else None
        dir_code = str(row[2]).strip().upper() if row[2] else ""
        mahalla = str(row[3]).strip() if row[3] else None
        phone = normalize_phone(str(row[4]))

        exists = (await db.execute(select(User).where(User.phone_number == phone))).scalar_one_or_none()
        if exists:
            continue

        db.add(
            User(
                phone_number=phone,
                full_name=full_name,
                position=position,
                direction_id=directions.get(dir_code),
                mahalla_name=mahalla,
                role=UserRole.IJROCHI,
                status=RegistrationStatus.PENDING,
                is_active_employee=True,
            )
        )
        created_count += 1

    await append_audit_log(
        db,
        action="users.excel_imported",
        entity_type="user_batch",
        entity_id=file.filename or "excel",
        channel=ChannelSource.WEB_PWA,
        actor_user_id=admin.id,
        payload={"created_count": created_count},
    )
    return {"imported_count": created_count}


# --- Guruhlar va Vaqtincha imzochi ---

@router.post("/groups/{chat_id}/approve")
async def approve_telegram_group(
    chat_id: int,
    payload: GroupApproveRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    admin = await _get_user(db, payload.admin_id)
    if admin.role != UserRole.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Faqat administrator tasdiqlay oladi")

    grp = (await db.execute(select(TelegramGroup).where(TelegramGroup.chat_id == chat_id))).scalar_one_or_none()
    if not grp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Guruh topilmadi")

    grp.is_approved = True
    grp.group_type = payload.group_type
    grp.direction_id = payload.direction_id
    grp.mahalla_name = payload.mahalla_name
    grp.pending_expires_at = None

    await append_audit_log(
        db,
        action="group.approved",
        entity_type="telegram_group",
        entity_id=chat_id,
        channel=ChannelSource.WEB_PWA,
        actor_user_id=admin.id,
        payload={"direction_id": payload.direction_id, "mahalla_name": payload.mahalla_name},
    )
    return {"chat_id": grp.chat_id, "is_approved": grp.is_approved}


@router.post("/delegations")
async def create_acting_delegation(
    payload: DelegationCreateRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    admin = await _get_user(db, payload.admin_id)
    try:
        d = await set_acting_signer(
            db,
            admin=admin,
            principal_user_id=payload.principal_user_id,
            acting_user_id=payload.acting_user_id,
            starts_at=payload.starts_at,
            ends_at=payload.ends_at,
            reason=payload.reason,
        )
        return {"id": d.id, "principal_user_id": d.principal_user_id, "acting_user_id": d.acting_user_id}
    except UserServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


# --- Muddatni uzaytirish ---

@router.post("/tasks/{task_code}/extensions")
async def api_request_extension(
    task_code: str,
    payload: ExtensionCreateRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topshiriq topilmadi")
    requester = await _get_user(db, payload.requester_id)
    try:
        req = await request_deadline_extension(
            db,
            task=task,
            requester=requester,
            new_due_at=payload.new_due_at,
            reason=payload.reason,
            channel=payload.channel,
        )
        return {"id": req.id, "decision": req.decision}
    except ExtensionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/extensions/{request_id}/zam-comment")
async def api_zam_extension_comment(
    request_id: int,
    payload: ExtensionZamCommentRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    req = (
        await db.execute(select(DeadlineExtensionRequest).where(DeadlineExtensionRequest.id == request_id))
    ).scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="So'rov topilmadi")
    zam = await _get_user(db, payload.zam_id)
    try:
        updated = await add_zam_extension_comment(
            db,
            req=req,
            zam=zam,
            comment=payload.comment,
            channel=payload.channel,
        )
        return {"id": updated.id, "zam_comment": updated.zam_comment}
    except ExtensionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/extensions/{request_id}/decide")
async def api_decide_extension(
    request_id: int,
    payload: ExtensionDecideRequest,
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    req = (
        await db.execute(select(DeadlineExtensionRequest).where(DeadlineExtensionRequest.id == request_id))
    ).scalar_one_or_none()
    if not req:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="So'rov topilmadi")
    davlat = await _get_user(db, payload.davlat_id)
    try:
        updated = await decide_deadline_extension(
            db,
            req=req,
            davlat=davlat,
            approve=payload.approve,
            channel=payload.channel,
        )
        return {"id": updated.id, "decision": updated.decision}
    except ExtensionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


# --- Hujjat yuklash, Saralanmagan ro'yxat va Ko'rish jurnali ---

@router.post("/documents/upload")
async def api_upload_document(
    uploader_id: int = Form(...),
    task_code: str | None = Form(None),
    channel_label: str = Form("Veb-platforma"),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    uploader = await _get_user(db, uploader_id)
    task = None
    if task_code:
        task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
        if not task:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topshiriq topilmadi")

    raw = await file.read()
    try:
        ver = await save_document_version(
            db,
            uploader=uploader,
            filename=file.filename or "fayl.bin",
            mime_type=file.content_type or "application/octet-stream",
            raw_bytes=raw,
            channel=ChannelSource.WEB_PWA,
            channel_label=channel_label,
            task=task,
        )
        return {
            "document_id": ver.document_id,
            "version_number": ver.version_number,
            "sha256_hash": ver.sha256_hash,
            "is_unsorted": task is None,
        }
    except DocumentSecurityError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/unsorted")
async def list_unsorted_documents(db: AsyncSession = Depends(get_db_session)) -> list[dict]:
    docs = (
        await db.execute(select(Document).where(Document.is_unsorted.is_(True)).order_by(Document.id.desc()))
    ).scalars().all()
    return [
        {
            "id": d.id,
            "uploaded_by_user_id": d.uploaded_by_user_id,
            "mahalla_name": d.mahalla_name,
            "channel": d.channel.value,
            "created_at": d.created_at.isoformat(),
        }
        for d in docs
    ]


@router.post("/documents/{document_id}/assign")
async def api_assign_unsorted(
    document_id: int,
    task_code: str = Form(...),
    actor_id: int = Form(...),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    doc = (await db.execute(select(Document).where(Document.id == document_id))).scalar_one_or_none()
    task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
    if not doc or not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hujjat yoki topshiriq topilmadi")
    actor = await _get_user(db, actor_id)
    try:
        await assign_unsorted_document_to_task(
            db,
            document=doc,
            task=task,
            actor=actor,
            channel=ChannelSource.WEB_PWA,
        )
        return {"document_id": doc.id, "task_code": task.task_code, "is_unsorted": False}
    except UnsortedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/documents/versions/{version_id}/download")
async def download_document_version(
    version_id: int,
    viewer_id: int,
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    """Faylni shifrdan yechib beradi va kim ochib ko'rganini o'zgarmas jurnalga yozadi."""
    viewer = await _get_user(db, viewer_id)
    ver = (await db.execute(select(DocumentVersion).where(DocumentVersion.id == version_id))).scalar_one_or_none()
    if not ver:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hujjat versiyasi topilmadi")

    import os
    file_path = os.path.join("storage", "encrypted_docs", ver.storage_object_key)
    if not os.path.exists(file_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fayl omborda topilmadi")

    with open(file_path, "rb") as f:
        encrypted = f.read()

    raw = decrypt_bytes(encrypted)
    await append_audit_log(
        db,
        action="document.viewed",
        entity_type="document_version",
        entity_id=ver.id,
        channel=ChannelSource.WEB_PWA,
        actor_user_id=viewer.id,
        actor_telegram_id=viewer.telegram_id,
        payload={"filename": ver.original_filename, "sha256": ver.sha256_hash},
    )
    return Response(
        content=raw,
        media_type=ver.mime_type,
        headers={"Content-Disposition": f'inline; filename="{ver.original_filename}"'},
    )