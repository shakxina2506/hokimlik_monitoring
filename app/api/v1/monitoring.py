import io
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.models.enums import DelayOwner, TaskStatus
from app.models.task import Task
from app.services.act_pdf_service import generate_execution_act_pdf
from app.services.delay_engine import evaluate_stage_delay

router = APIRouter(prefix="/monitoring", tags=["Monitoring & Exports"])


@router.get("/hokim-overview")
async def hokim_overview(db: AsyncSession = Depends(get_db_session)) -> dict:
    tasks = (await db.execute(select(Task).order_by(Task.is_hokim_task.desc(), Task.id.desc()))).scalars().all()

    total = len(tasks)
    completed = sum(1 for t in tasks if t.status == TaskStatus.BAJARILDI)
    in_progress = sum(1 for t in tasks if t.status in (TaskStatus.YANGI, TaskStatus.IJRODA, TaskStatus.QAYTARILDI))
    awaiting_sign = sum(
        1 for t in tasks if t.status in (TaskStatus.ZAM_IMZOSIDA, TaskStatus.DAVLAT_IMZOSIDA)
    )

    overdue_items: list[dict] = []
    davlat_delayed: list[dict] = []
    zam_delayed: list[dict] = []
    executor_delayed: list[dict] = []

    for t in tasks:
        if t.status in (TaskStatus.BAJARILDI, TaskStatus.BEKOR_QILINDI):
            continue
        owner, hours, _ = await evaluate_stage_delay(db, t)
        if owner != DelayOwner.NONE:
            item = {
                "task_code": t.task_code,
                "title": t.title,
                "status": t.status.value,
                "delay_owner": owner.value,
                "delay_hours": hours,
                "is_hokim_task": t.is_hokim_task,
            }
            overdue_items.append(item)
            if owner == DelayOwner.DAVLAT_AKA:
                davlat_delayed.append(item)
            elif owner == DelayOwner.ZAM:
                zam_delayed.append(item)
            elif owner == DelayOwner.IJROCHI:
                executor_delayed.append(item)

    overdue_items.sort(key=lambda x: (not x["is_hokim_task"], -x["delay_hours"]))

    return {
        "summary": {
            "total": total,
            "completed_two_signatures": completed,
            "in_progress": in_progress,
            "awaiting_signatures": awaiting_sign,
            "overdue_total": len(overdue_items),
            "davlat_aka_delayed_count": len(davlat_delayed),
            "zam_delayed_count": len(zam_delayed),
            "executor_delayed_count": len(executor_delayed),
        },
        "davlat_aka_delayed_block": davlat_delayed,
        "attention_required": overdue_items,
    }


@router.get("/export/excel")
async def export_tasks_excel(db: AsyncSession = Depends(get_db_session)) -> Response:
    tasks = (await db.execute(select(Task).order_by(Task.id.asc()))).scalars().all()
    wb = Workbook()
    ws = wb.active
    ws.title = "Topshiriqlar"
    ws.append(["Kod", "Mazmun", "Holat", "Zam imzo", "Davlat aka imzo", "Kechikish egasi", "Kechikish (soat)"])

    for t in tasks:
        owner, hours, _ = await evaluate_stage_delay(db, t)
        ws.append([
            t.task_code,
            t.title,
            t.status.value,
            t.zam_signed_at.isoformat() if t.zam_signed_at else "-",
            t.davlat_signed_at.isoformat() if t.davlat_signed_at else "-",
            owner.value,
            hours,
        ])

    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="hokimlik_monitoring.xlsx"'},
    )


@router.get("/tasks/{task_code}/act-pdf")
async def download_task_act_pdf(task_code: str, db: AsyncSession = Depends(get_db_session)) -> Response:
    task = (await db.execute(select(Task).where(Task.task_code == task_code))).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topshiriq topilmadi")
    if task.status != TaskStatus.BAJARILDI:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ijro dalolatnomasi faqat ikkala imzo qo'yilgach ('bajarildi') shakllanadi.",
        )

    pdf_bytes, pdf_sha256 = await generate_execution_act_pdf(db, task)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="dalolatnoma_{task.task_code}.pdf"',
            "X-Document-SHA256": pdf_sha256,
        },
    )