from datetime import datetime, timedelta, timezone
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import LockStatus, Seat, SeatLock


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def expire_stale_locks(
    db: Session,
    seat_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
) -> None:
    now = utc_now()
    stmt = (
        update(SeatLock)
        .where(
            SeatLock.status == LockStatus.HELD,
            SeatLock.expires_at <= now,
        )
        .values(status=LockStatus.EXPIRED, updated_at=now)
    )
    if seat_id is not None:
        stmt = stmt.where(SeatLock.seat_id == seat_id)
    elif event_id is not None:
        seat_ids = select(Seat.id).where(Seat.event_id == event_id)
        stmt = stmt.where(SeatLock.seat_id.in_(seat_ids))
    db.execute(stmt)


def acquire_seat_lock(
    db: Session,
    seat_id: uuid.UUID,
    holder_id: str,
    ttl_seconds: int | None = None,
) -> SeatLock:
    effective_ttl = ttl_seconds if ttl_seconds is not None else settings.default_lock_ttl_seconds
    now = utc_now()
    expires_at = now + timedelta(seconds=effective_ttl)

    seat = db.execute(select(Seat).where(Seat.id == seat_id).with_for_update()).scalar_one_or_none()
    if seat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Seat not found")

    expire_stale_locks(db, seat_id=seat_id)

    active_lock = db.execute(
        select(SeatLock).where(
            SeatLock.seat_id == seat_id,
            SeatLock.status.in_([LockStatus.HELD, LockStatus.CONFIRMED]),
        )
    ).scalar_one_or_none()
    if active_lock is not None:
        if active_lock.status == LockStatus.HELD and active_lock.holder_id == holder_id:
            db.commit()
            db.refresh(active_lock)
            return active_lock
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Seat is currently {active_lock.status.value}",
        )

    lock = SeatLock(
        seat_id=seat_id,
        holder_id=holder_id,
        lock_token=uuid.uuid4(),
        status=LockStatus.HELD,
        expires_at=expires_at,
        created_at=now,
        updated_at=now,
    )
    db.add(lock)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Seat is already locked",
        ) from exc

    db.refresh(lock)
    return lock


def confirm_seat_lock(
    db: Session,
    seat_id: uuid.UUID,
    lock_token: uuid.UUID,
    holder_id: str | None = None,
) -> SeatLock:
    now = utc_now()
    seat = db.execute(select(Seat).where(Seat.id == seat_id).with_for_update()).scalar_one_or_none()
    if seat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Seat not found")

    expire_stale_locks(db, seat_id=seat_id)

    lock = db.execute(
        select(SeatLock).where(SeatLock.seat_id == seat_id, SeatLock.lock_token == lock_token)
    ).scalar_one_or_none()
    if lock is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lock token not found for seat")

    if holder_id is not None and lock.holder_id != holder_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Holder mismatch")

    if lock.status == LockStatus.CONFIRMED:
        db.commit()
        return lock

    if lock.status == LockStatus.EXPIRED:
        db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Lock has expired")

    if lock.status != LockStatus.HELD:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot confirm lock in {lock.status.value} state",
        )

    lock.status = LockStatus.CONFIRMED
    lock.updated_at = now
    db.commit()
    db.refresh(lock)
    return lock


def release_seat_lock(
    db: Session,
    seat_id: uuid.UUID,
    lock_token: uuid.UUID,
    holder_id: str | None = None,
) -> SeatLock:
    now = utc_now()
    seat = db.execute(select(Seat).where(Seat.id == seat_id).with_for_update()).scalar_one_or_none()
    if seat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Seat not found")

    expire_stale_locks(db, seat_id=seat_id)

    lock = db.execute(
        select(SeatLock).where(SeatLock.seat_id == seat_id, SeatLock.lock_token == lock_token)
    ).scalar_one_or_none()
    if lock is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lock token not found for seat")

    if holder_id is not None and lock.holder_id != holder_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Holder mismatch")

    if lock.status in (LockStatus.RELEASED, LockStatus.EXPIRED):
        db.commit()
        return lock

    if lock.status == LockStatus.CONFIRMED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Confirmed seat lock cannot be released",
        )

    if lock.status == LockStatus.HELD:
        lock.status = LockStatus.RELEASED
        lock.updated_at = now
        db.commit()
        db.refresh(lock)

    return lock
