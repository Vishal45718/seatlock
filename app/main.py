from contextlib import asynccontextmanager
import uuid

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.db import Base, engine, get_db
from app.locking import acquire_seat_lock, confirm_seat_lock, expire_stale_locks, release_seat_lock
from app.models import Event, LockStatus, Seat, SeatLock
from app.schemas import (
    EventCreate,
    EventOut,
    LockRequest,
    LockResponse,
    LockStateResponse,
    SeatAvailabilityOut,
    SeatOut,
    SeatsBulkCreate,
    TokenActionRequest,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="SeatLock API", lifespan=lifespan)


@app.get("/health", status_code=status.HTTP_200_OK)
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection failed",
        ) from exc
    return {"status": "ok", "database": "reachable"}


@app.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
def create_event(payload: EventCreate, db: Session = Depends(get_db)) -> Event:
    event = Event(name=payload.name, starts_at=payload.starts_at)
    db.add(event)
    db.commit()
    db.refresh(event)
    return event


@app.post("/events/{event_id}/seats", response_model=list[SeatOut], status_code=status.HTTP_201_CREATED)
def create_seats(
    event_id: uuid.UUID,
    payload: SeatsBulkCreate,
    db: Session = Depends(get_db),
) -> list[Seat]:
    event = db.execute(select(Event).where(Event.id == event_id)).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    seats = [Seat(event_id=event_id, seat_label=label.strip()) for label in payload.seat_labels]
    db.add_all(seats)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Duplicate seat_label for event",
        ) from exc

    for seat in seats:
        db.refresh(seat)
    return seats


@app.get("/events/{event_id}/seats", response_model=list[SeatAvailabilityOut])
def list_event_seats(event_id: uuid.UUID, db: Session = Depends(get_db)) -> list[SeatAvailabilityOut]:
    event = db.execute(select(Event).where(Event.id == event_id)).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    expire_stale_locks(db, event_id=event_id)
    db.commit()

    seats = db.execute(
        select(Seat).where(Seat.event_id == event_id).order_by(Seat.seat_label)
    ).scalars().all()
    seat_ids = [s.id for s in seats]

    active_locks_by_seat: dict[uuid.UUID, SeatLock] = {}
    if seat_ids:
        locks = db.execute(
            select(SeatLock).where(
                SeatLock.seat_id.in_(seat_ids),
                SeatLock.status.in_([LockStatus.HELD, LockStatus.CONFIRMED]),
            )
        ).scalars().all()
        active_locks_by_seat = {lk.seat_id: lk for lk in locks}

    result: list[SeatAvailabilityOut] = []
    for seat in seats:
        lk = active_locks_by_seat.get(seat.id)
        if lk is None:
            result.append(
                SeatAvailabilityOut(
                    seat_id=seat.id,
                    seat_label=seat.seat_label,
                    state="AVAILABLE",
                )
            )
        else:
            result.append(
                SeatAvailabilityOut(
                    seat_id=seat.id,
                    seat_label=seat.seat_label,
                    state=lk.status.value,
                    holder_id=lk.holder_id,
                    expires_at=lk.expires_at if lk.status == LockStatus.HELD else None,
                )
            )
    return result


@app.post("/seats/{seat_id}/lock", response_model=LockResponse, status_code=status.HTTP_201_CREATED)
def lock_seat(
    seat_id: uuid.UUID,
    payload: LockRequest,
    db: Session = Depends(get_db),
) -> LockResponse:
    lock = acquire_seat_lock(
        db=db,
        seat_id=seat_id,
        holder_id=payload.holder_id,
        ttl_seconds=payload.ttl_seconds,
    )
    return LockResponse(
        lock_id=lock.id,
        seat_id=lock.seat_id,
        holder_id=lock.holder_id,
        lock_token=lock.lock_token,
        status=lock.status,
        expires_at=lock.expires_at,
    )


@app.post("/seats/{seat_id}/confirm", response_model=LockStateResponse)
def confirm_seat(
    seat_id: uuid.UUID,
    payload: TokenActionRequest,
    db: Session = Depends(get_db),
) -> LockStateResponse:
    lock = confirm_seat_lock(
        db=db,
        seat_id=seat_id,
        lock_token=payload.lock_token,
        holder_id=payload.holder_id,
    )
    return LockStateResponse(
        lock_id=lock.id,
        seat_id=lock.seat_id,
        holder_id=lock.holder_id,
        status=lock.status,
        expires_at=lock.expires_at,
        updated_at=lock.updated_at,
    )


@app.post("/seats/{seat_id}/release", response_model=LockStateResponse)
def release_seat(
    seat_id: uuid.UUID,
    payload: TokenActionRequest,
    db: Session = Depends(get_db),
) -> LockStateResponse:
    lock = release_seat_lock(
        db=db,
        seat_id=seat_id,
        lock_token=payload.lock_token,
        holder_id=payload.holder_id,
    )
    return LockStateResponse(
        lock_id=lock.id,
        seat_id=lock.seat_id,
        holder_id=lock.holder_id,
        status=lock.status,
        expires_at=lock.expires_at,
        updated_at=lock.updated_at,
    )
