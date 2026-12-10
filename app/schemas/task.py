from datetime import datetime
from pydantic import BaseModel, Field

from app.models.enums import ChannelSource, DelayOwner, ExpectedDocType, TaskStatus


class TaskCreateRequest(BaseModel):
    creator_id: int
    direction_id: int
    assignee_user_id: int
    title: str = Field(..., min_length=3, max_length=500)
    description: str | None = None
    due_at: datetime
    expected_doc_type: ExpectedDocType = ExpectedDocType.ANY_FILE
    require_live_photo: bool = False
    channel: ChannelSource = ChannelSource.WEB_PWA


class TaskSubmitRequest(BaseModel):
    actor_id: int
    comment: str | None = None
    channel: ChannelSource = ChannelSource.WEB_PWA


class TaskSignRequest(BaseModel):
    signer_id: int
    comment: str | None = None
    channel: ChannelSource = ChannelSource.WEB_PWA


class TaskReturnRequest(BaseModel):
    signer_id: int
    reason: str = Field(..., min_length=2)
    channel: ChannelSource = ChannelSource.WEB_PWA


class TaskCancelRequest(BaseModel):
    actor_id: int
    reason: str = Field(..., min_length=2)
    channel: ChannelSource = ChannelSource.WEB_PWA


class TaskResponse(BaseModel):
    id: int
    task_code: str
    title: str
    status: TaskStatus
    is_hokim_task: bool
    direction_id: int
    assignee_user_id: int
    zam_user_id: int
    davlat_user_id: int
    due_at: datetime
    original_due_at: datetime
    is_deadline_extended: bool
    submitted_on_time: bool | None
    zam_signed_at: datetime | None
    davlat_signed_at: datetime | None
    completed_at: datetime | None
    current_delay_owner: DelayOwner = DelayOwner.NONE
    current_delay_hours: int = 0

    model_config = {"from_attributes": True}