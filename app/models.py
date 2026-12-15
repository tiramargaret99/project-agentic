from typing import Literal

from pydantic import BaseModel, Field


class TaskCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    steps: int = Field(default=3, ge=1, le=8)


class TaskResponse(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed"]


class TaskDetail(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed"]
    prompt: str
    steps: int
    result: str | None = None
    error: str | None = None
    queued_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
