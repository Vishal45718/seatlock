# SeatLock

Transactional seat reservation and time-bounded lock service built with FastAPI, SQLAlchemy 2.0, PostgreSQL 16, and Docker Compose.

## Concurrency & Correctness Design

- Row-level serialization: Locking, confirming, and releasing a seat acquire a FOR UPDATE lock on the target Seat row inside a PostgreSQL transaction.
- Partial unique index: uq_seat_locks_active_seat enforces at most one active (HELD or CONFIRMED) lock per seat_id at the database level while keeping historical RELEASED or EXPIRED rows for auditability.
- TTL expiration: Stale HELD locks with expires_at <= now() transition to EXPIRED before evaluating availability, locking, confirming, or releasing.
- Idempotent retries: Repeating a lock request for the same active holder or repeating a confirm/release with the same valid lock_token safely returns the current lock state.

## Endpoints

- GET /health — API health + SELECT 1 database check
- POST /events — Create an event
- POST /events/{event_id}/seats — Bulk-create seats for an event
- GET /events/{event_id}/seats — List seat availability (AVAILABLE, HELD, CONFIRMED) after expiring stale holds
- POST /seats/{seat_id}/lock — Acquire a time-limited HELD lock (201 on acquire, 409 on conflict)
- POST /seats/{seat_id}/confirm — Confirm a HELD lock with lock_token
- POST /seats/{seat_id}/release — Release a HELD lock early with lock_token

## Run Locally with Docker Compose

1. Create .env with POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, and DATABASE_URL (pointing to db:5432 inside Compose).
2. Start the services:
   docker compose up -d --build
3. Run the end-to-end test suite against the running API:
   .venv/bin/pytest -v
