import hashlib
import io
import os

import qrcode
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.document import Document, DocumentVersion
from app.models.task import Task, TaskSignature
from app.models.user import User

settings = get_settings()


def tempfile_or_storage() -> str:
    path = os.path.join("storage", "tmp")
    os.makedirs(path, exist_ok=True)
    return path


async def generate_execution_act_pdf(db: AsyncSession, task: Task) -> tuple[bytes, str]:
    """
    Ikki imzodan keyin yaratiladigan Ijro dalolatnomasi PDF va uning SHA-256 raqamli izi.
    Qaytaradi: (pdf_bytes, pdf_sha256)
    """
    assignee = (await db.execute(select(User).where(User.id == task.assignee_user_id))).scalar_one_or_none()
    sigs = (
        await db.execute(
            select(TaskSignature)
            .where(TaskSignature.task_id == task.id, TaskSignature.is_invalidated.is_(False))
            .order_by(TaskSignature.id.asc())
        )
    ).scalars().all()

    docs = (
        await db.execute(select(Document).where(Document.task_id == task.id).order_by(Document.id.asc()))
    ).scalars().all()
    doc_lines: list[str] = []
    for doc in docs:
        ver = (
            await db.execute(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == doc.id)
                .order_by(DocumentVersion.version_number.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if ver:
            doc_lines.append(f"v{ver.version_number} | {ver.original_filename} | SHA256: {ver.sha256_hash[:24]}...")

    sig_lines: list[str] = []
    for s in sigs:
        signer = (await db.execute(select(User).where(User.id == s.signer_user_id))).scalar_one_or_none()
        signer_name = signer.full_name if signer else f"ID:{s.signer_user_id}"
        if s.acting_for_user_id:
            principal = (await db.execute(select(User).where(User.id == s.acting_for_user_id))).scalar_one_or_none()
            p_name = principal.full_name if principal else f"ID:{s.acting_for_user_id}"
            signer_name = f"{signer_name} ({p_name} o'rniga)"
        signed_local = s.signed_at.astimezone(settings.tz).strftime("%d.%m.%Y %H:%M:%S")
        sig_lines.append(f"{s.stage.value}: {signer_name} — {signed_local} (SHA: {s.content_sha256[:16]}...)")

    due_local = task.due_at.astimezone(settings.tz).strftime("%d.%m.%Y %H:%M")
    done_local = (
        task.completed_at.astimezone(settings.tz).strftime("%d.%m.%Y %H:%M")
        if task.completed_at
        else "Tasdiqlanmagan"
    )

    qr_payload = f"ACT:{task.task_code}|STATUS:{task.status.value}|DONE:{done_local}|SIGS:{len(sigs)}"
    qr_img = qrcode.make(qr_payload)
    qr_buf = io.BytesIO()
    qr_img.save(qr_buf, format="PNG")
    qr_buf.seek(0)

    qr_temp_path = os.path.join(tempfile_or_storage(), f"qr_{task.task_code}.png")
    with open(qr_temp_path, "wb") as f:
        f.write(qr_buf.getvalue())

    pdf_buf = io.BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=A4)
    width, height = A4

    y = height - 50
    c.setFont("Helvetica-Bold", 15)
    c.drawString(45, y, "IJRO DALOLATNOMASI (TUMAN HOKIMLIGI MONITORINGI)")

    y -= 28
    c.setFont("Helvetica", 11)
    lines = [
        f"Topshiriq raqami: {task.task_code}",
        f"Mazmuni: {task.title}",
        f"Mas'ul ijrochi: {assignee.full_name if assignee else task.assignee_user_id}",
        f"Belgilangan muddat: {due_local}",
        f"Yakuniy bajarilgan vaqt (2 imzo): {done_local}",
        " ",
        "Imzolar zanjiri:",
    ]
    for line in lines + sig_lines + [" ", "Biriktirilgan hujjatlar (oxirgi versiyalar):"] + (
        doc_lines or ["Hujjat biriktirilmagan"]
    ):
        c.drawString(45, y, line[:105])
        y -= 18
        if y < 120:
            c.showPage()
            y = height - 50
            c.setFont("Helvetica", 11)

    qr_x = width - 135
    c.drawImage(qr_temp_path, qr_x, 35, width=85, height=85)
    c.setFont("Helvetica", 8)
    c.drawString(qr_x + 15, 25, f"QR: {task.task_code}")
    c.showPage()
    c.save()

    if os.path.exists(qr_temp_path):
        os.remove(qr_temp_path)

    pdf_bytes = pdf_buf.getvalue()
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    return pdf_bytes, pdf_sha256