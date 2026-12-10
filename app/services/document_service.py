import asyncio
import base64
import hashlib
import os
import shutil
import tempfile
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.document import Document, DocumentVersion
from app.models.enums import ChannelSource, TaskStatus
from app.models.task import Task, TaskSignature, TaskTransition
from app.models.user import User
from app.services.audit_service import append_audit_log

settings = get_settings()

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".jpg", ".jpeg", ".png", ".heic"}
BLOCKED_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".sh", ".ps1", ".msi", ".dll", ".so",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".docm", ".xlsm", ".pptm",
}


class DocumentSecurityError(Exception):
    """Fayl turi, hajmi yoki antivirus tekshiruvidan o'tmaganda chiqariladi."""


def get_cipher() -> Fernet:
    key = settings.FILE_ENCRYPTION_KEY.strip()
    if not key:
        digest = hashlib.sha256(b"hokimlik-local-dev-key").digest()
        key = base64.urlsafe_b64encode(digest).decode("utf-8")
    return Fernet(key.encode("utf-8"))


def encrypt_bytes(data: bytes) -> bytes:
    return get_cipher().encrypt(data)


def decrypt_bytes(encrypted_data: bytes) -> bytes:
    try:
        return get_cipher().decrypt(encrypted_data)
    except InvalidToken as exc:
        raise DocumentSecurityError("Shifrlangan faylni ochishda kalit mos kelmadi.") from exc


def validate_file_rules(filename: str, size_bytes: int, channel: ChannelSource) -> str:
    ext = os.path.splitext(filename.lower())[1]
    if not ext or ext in BLOCKED_EXTENSIONS or ext not in ALLOWED_EXTENSIONS:
        raise DocumentSecurityError(f"Ruxsat etilmagan fayl turi: {ext or 'noma’lum'}")

    max_bytes = (
        20 * 1024 * 1024
        if channel in (ChannelSource.TELEGRAM_GROUP, ChannelSource.TELEGRAM_DM)
        else 100 * 1024 * 1024
    )
    if size_bytes <= 0 or size_bytes > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        raise DocumentSecurityError(f"Fayl hajmi ruxsat etilgan {limit_mb} MB chegaradan oshdi.")
    return ext


async def scan_with_clamav(file_bytes: bytes, filename: str) -> bool:
    """ClamAV (clamdscan) mavjud bo'lsa skanerlaydi; topilmasa True qaytaradi."""
    if not shutil.which("clamdscan"):
        return True

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(filename)[1]) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name

    try:
        proc = await asyncio.create_subprocess_exec(
            "clamdscan",
            "--no-summary",
            tmp_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        return proc.returncode == 0
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def save_document_version(
    db: AsyncSession,
    *,
    uploader: User,
    filename: str,
    mime_type: str,
    raw_bytes: bytes,
    channel: ChannelSource,
    channel_label: str | None = None,
    task: Task | None = None,
    document: Document | None = None,
    mahalla_name: str | None = None,
    captured_at: datetime | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    device_info: str | None = None,
) -> DocumentVersion:
    ext = validate_file_rules(filename, len(raw_bytes), channel)
    is_clean = await scan_with_clamav(raw_bytes, filename)
    if not is_clean:
        await append_audit_log(
            db,
            action="document.antivirus_blocked",
            entity_type="task" if task else "unsorted_document",
            entity_id=task.task_code if task else "unsorted",
            channel=channel,
            actor_user_id=uploader.id,
            actor_telegram_id=uploader.telegram_id,
            payload={"filename": filename, "size": len(raw_bytes)},
        )
        raise DocumentSecurityError("Fayl antivirus tekshiruvidan o'tmadi va rad etildi.")

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now(timezone.utc)

    if document is None:
        document = Document(
            task_id=task.id if task else None,
            is_unsorted=(task is None),
            mahalla_name=mahalla_name or (uploader.mahalla_name if task is None else None),
            uploaded_by_user_id=uploader.id,
            channel=channel,
            channel_label=channel_label,
        )
        db.add(document)
        await db.flush()
        next_version = 1
    else:
        max_ver = (
            await db.execute(
                select(func.max(DocumentVersion.version_number)).where(DocumentVersion.document_id == document.id)
            )
        ).scalar_one_or_none() or 0
        next_version = max_ver + 1

    storage_dir = os.path.join("storage", "encrypted_docs")
    os.makedirs(storage_dir, exist_ok=True)
    object_key = f"doc_{document.id}_v{next_version}_{sha256_hex[:12]}{ext}.enc"
    full_path = os.path.join(storage_dir, object_key)

    encrypted_payload = encrypt_bytes(raw_bytes)
    with open(full_path, "wb") as f:
        f.write(encrypted_payload)

    version = DocumentVersion(
        document_id=document.id,
        version_number=next_version,
        original_filename=filename,
        mime_type=mime_type,
        file_size_bytes=len(raw_bytes),
        sha256_hash=sha256_hex,
        storage_object_key=object_key,
        is_encrypted=True,
        antivirus_clean=True,
        antivirus_scanned_at=now,
        captured_at=captured_at,
        latitude=latitude,
        longitude=longitude,
        device_info=device_info,
        uploaded_at=now,
    )
    db.add(version)
    await db.flush()

    if task is not None and task.status in (
        TaskStatus.ZAM_IMZOSIDA,
        TaskStatus.DAVLAT_IMZOSIDA,
        TaskStatus.BAJARILDI,
    ):
        old_sigs = (await db.execute(select(TaskSignature).where(TaskSignature.task_id == task.id))).scalars().all()
        for sig in old_sigs:
            sig.is_invalidated = True
        prev_status = task.status
        task.zam_signed_at = None
        task.zam_signed_by_id = None
        task.davlat_signed_at = None
        task.davlat_signed_by_id = None
        task.completed_at = None
        task.status = TaskStatus.ZAM_IMZOSIDA
        task.current_stage_started_at = now
        db.add(
            TaskTransition(
                task_id=task.id,
                from_status=prev_status,
                to_status=TaskStatus.ZAM_IMZOSIDA,
                actor_user_id=uploader.id,
                comment="Yangi hujjat versiyasi yuklangani sababli qayta imzoga yuborildi",
            )
        )

    await append_audit_log(
        db,
        action="document.version_uploaded",
        entity_type="document",
        entity_id=str(document.id),
        channel=channel,
        actor_user_id=uploader.id,
        actor_telegram_id=uploader.telegram_id,
        payload={
            "task_code": task.task_code if task else None,
            "filename": filename,
            "version": next_version,
            "sha256": sha256_hex,
            "channel_label": channel_label,
        },
    )
    return version