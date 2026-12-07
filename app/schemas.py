from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.models import LockStatus


class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    starts_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    starts_at: datetime
    created_at: datetime


class SeatsBulkCreate(BaseModel):
    seat_labels: list[str] = Field(min_length=1, max_length=500)


class SeatOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    seat_label: str
    created_at: datetime


class SeatAvailabilityOut(BaseModel):
    seat_id: uuid.UUID
    seat_label: str
    state: str  # AVAILABLE | HELD | CONFIRMED
    holder_id: str | None = None
    expires_at: datetime | None = None


class LockRequest(BaseModel):
    holder_id: str = Field(min_length=1, max_length=128)
    ttl_seconds: int | None = Field(default=None, ge=1, le=86400)


class LockResponse(BaseModel):
    lock_id: uuid.UUID
    seat_id: uuid.UUID
    holder_id: str
    lock_token: uuid.UUID
    status: LockStatus
    expires_at: datetime


class TokenActionRequest(BaseModel):
    lock_token: uuid.UUID
    holder_id: str | None = Field(default=None, min_length=1, max_length=128)


class LockStateResponse(BaseModel):
    lock_id: uuid.UUID
    seat_id: uuid.UUID
    holder_id: str
    status: LockStatus
    expires_at: datetime
    updated_at: datetime
