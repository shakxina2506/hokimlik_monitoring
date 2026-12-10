from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.models.enums import ChannelSource
from app.models.task import Task
from app.models.user import User
from app.schemas.task import (
    TaskCancelRequest,
    TaskCreateRequest,
    TaskResponse,
    TaskReturnRequest,
    TaskSignRequest,
    TaskSubmitRequest,
)
from app.services.delay_engine import evaluate_stage_delay
from app.services.workflow_service import (
    WorkflowError,
    accept_task,
    cancel_task,
    create_task,
    return_task,
    sign_task,
    submit_task_for_signature,
)

router = APIRouter(prefix="/tasks", tags=["Tasks & Signatures"])


async def _to_response(db: AsyncSession, task: Task) -> TaskResponse:
    delay_owner, delay_hours, _ = await evaluate_stage_delay(db, task)
    return TaskResponse(
        id=task.id,
        task_code=task.task_code,
        title=task.title,
        status=task.status,
        is_hokim_task=task.is_hokim_task,
        direction_id=task.direction_id,
        assignee_user_id=task.assignee_user_id,
        zam_user_id=task.zam_user_id,
        davlat_user_id=task.davlat_user_id,
        due_at=task.due_at,
        original_due_at=task.original_due_at,
        is_deadline_extended=task.is_deadline_extended,
        submitted_on_time=task.submitted_on_time,
        zam_signed_at=task.zam_signed_at,
        davlat_signed_at=task.davlat_signed_at,
        completed_at=task.completed_at,
        current_delay_owner=delay_owner,
        current_delay_hours=delay_hours,
    )


async def _get_task_or_404(db: AsyncSession, task_code: str) -> Task:
    stmt = select(Task).where(Task.task_code == task_code)
    task = (await db.execute(stmt)).scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topshiriq topilmadi")
    return task


async def _get_user_or_404(db: AsyncSession, user_id: int) -> User:
    stmt = select(User).where(User.id == user_id, User.is_active_employee.is_(True))
    user = (await db.execute(stmt)).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Faol foydalanuvchi topilmadi")
    return user


@router.get("", response_model=list[TaskResponse])
async def list_tasks(db: AsyncSession = Depends(get_db_session)) -> list[TaskResponse]:
    tasks = (await db.execute(select(Task).order_by(Task.is_hokim_task.desc(), Task.id.desc()))).scalars().all()
    return [await _to_response(db, t) for t in tasks]


@router.post("", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
async def api_create_task(payload: TaskCreateRequest, db: AsyncSession = Depends(get_db_session)) -> TaskResponse:
    creator = await _get_user_or_404(db, payload.creator_id)
    try:
        task = await create_task(
            db,
            creator=creator,
            direction_id=payload.direction_id,
            assignee_user_id=payload.assignee_user_id,
            title=payload.title,
            description=payload.description,
            due_at=payload.due_at,
            expected_doc_type=payload.expected_doc_type,
            require_live_photo=payload.require_live_photo,
            channel=payload.channel,
        )
        return await _to_response(db, task)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{task_code}/accept", response_model=TaskResponse)
async def api_accept_task(
    task_code: str,
    actor_id: int,
    db: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    task = await _get_task_or_404(db, task_code)
    actor = await _get_user_or_404(db, actor_id)
    try:
        updated = await accept_task(db, task=task, actor=actor, channel=ChannelSource.API)
        return await _to_response(db, updated)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{task_code}/submit", response_model=TaskResponse)
async def api_submit_task(
    task_code: str,
    payload: TaskSubmitRequest,
    db: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    task = await _get_task_or_404(db, task_code)
    actor = await _get_user_or_404(db, payload.actor_id)
    try:
        updated = await submit_task_for_signature(
            db,
            task=task,
            actor=actor,
            channel=payload.channel,
            comment=payload.comment,
        )
        return await _to_response(db, updated)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{task_code}/sign", response_model=TaskResponse)
async def api_sign_task(
    task_code: str,
    payload: TaskSignRequest,
    db: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    task = await _get_task_or_404(db, task_code)
    signer = await _get_user_or_404(db, payload.signer_id)
    try:
        updated = await sign_task(
            db,
            task=task,
            signer=signer,
            channel=payload.channel,
            comment=payload.comment,
        )
        return await _to_response(db, updated)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{task_code}/return", response_model=TaskResponse)
async def api_return_task(
    task_code: str,
    payload: TaskReturnRequest,
    db: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    task = await _get_task_or_404(db, task_code)
    signer = await _get_user_or_404(db, payload.signer_id)
    try:
        updated = await return_task(
            db,
            task=task,
            signer=signer,
            reason=payload.reason,
            channel=payload.channel,
        )
        return await _to_response(db, updated)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{task_code}/cancel", response_model=TaskResponse)
async def api_cancel_task(
    task_code: str,
    payload: TaskCancelRequest,
    db: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    task = await _get_task_or_404(db, task_code)
    actor = await _get_user_or_404(db, payload.actor_id)
    try:
        updated = await cancel_task(
            db,
            task=task,
            actor=actor,
            reason=payload.reason,
            channel=payload.channel,
        )
        return await _to_response(db, updated)
    except WorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc