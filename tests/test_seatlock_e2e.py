from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
import time
import uuid

import httpx
import pytest

BASE_URL = os.getenv("SEATLOCK_BASE_URL", "http://localhost:8001")


@pytest.fixture
def client() -> httpx.Client:
    with httpx.Client(base_url=BASE_URL, timeout=10.0) as c:
        resp = c.get("/health")
        assert resp.status_code == 200
        yield c


def create_event_and_seats(client: httpx.Client, labels: list[str]) -> tuple[str, list[dict]]:
    ev_resp = client.post(
        "/events",
        json={
            "name": f"Test Event {uuid.uuid4().hex[:8]}",
            "starts_at": "2026-12-25T18:00:00Z",
        },
    )
    assert ev_resp.status_code == 201
    event_id = ev_resp.json()["id"]

    seats_resp = client.post(f"/events/{event_id}/seats", json={"seat_labels": labels})
    assert seats_resp.status_code == 201
    return event_id, seats_resp.json()


def test_concurrent_lock_race_single_winner(client: httpx.Client) -> None:
    event_id, seats = create_event_and_seats(client, ["A1", "A2"])
    target_seat_id = seats[0]["id"]

    def attempt_lock(idx: int) -> int:
        with httpx.Client(base_url=BASE_URL, timeout=10.0) as worker:
            r = worker.post(
                f"/seats/{target_seat_id}/lock",
                json={"holder_id": f"user-{idx}", "ttl_seconds": 60},
            )
            return r.status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(attempt_lock, range(10)))

    counts = Counter(statuses)
    assert counts[201] == 1, f"Expected exactly 1 lock winner, got {counts}"
    assert counts[409] == 9, f"Expected 9 conflicts, got {counts}"

    avail = client.get(f"/events/{event_id}/seats")
    assert avail.status_code == 200
    by_label = {row["seat_label"]: row for row in avail.json()}
    assert by_label["A1"]["state"] == "HELD"
    assert by_label["A2"]["state"] == "AVAILABLE"


def test_confirm_and_release_flow(client: httpx.Client) -> None:
    event_id, seats = create_event_and_seats(client, ["B1", "B2"])
    seat_b1 = seats[0]["id"]
    seat_b2 = seats[1]["id"]

    # Lock B1 and confirm with matching token
    lock_b1 = client.post(
        f"/seats/{seat_b1}/lock",
        json={"holder_id": "alice", "ttl_seconds": 120},
    ).json()
    wrong_confirm = client.post(
        f"/seats/{seat_b1}/confirm",
        json={"lock_token": str(uuid.uuid4()), "holder_id": "alice"},
    )
    assert wrong_confirm.status_code == 404

    ok_confirm = client.post(
        f"/seats/{seat_b1}/confirm",
        json={"lock_token": lock_b1["lock_token"], "holder_id": "alice"},
    )
    assert ok_confirm.status_code == 200
    assert ok_confirm.json()["status"] == "CONFIRMED"

    # Confirmed seat cannot be locked again
    re_lock_b1 = client.post(
        f"/seats/{seat_b1}/lock",
        json={"holder_id": "bob", "ttl_seconds": 120},
    )
    assert re_lock_b1.status_code == 409

    # Lock B2, release it, then let another holder lock B2
    lock_b2 = client.post(
        f"/seats/{seat_b2}/lock",
        json={"holder_id": "alice", "ttl_seconds": 120},
    ).json()
    released = client.post(
        f"/seats/{seat_b2}/release",
        json={"lock_token": lock_b2["lock_token"], "holder_id": "alice"},
    )
    assert released.status_code == 200
    assert released.json()["status"] == "RELEASED"

    bob_lock_b2 = client.post(
        f"/seats/{seat_b2}/lock",
        json={"holder_id": "bob", "ttl_seconds": 120},
    )
    assert bob_lock_b2.status_code == 201
    assert bob_lock_b2.json()["holder_id"] == "bob"

    avail = {r["seat_label"]: r["state"] for r in client.get(f"/events/{event_id}/seats").json()}
    assert avail == {"B1": "CONFIRMED", "B2": "HELD"}


def test_lock_expires_after_ttl(client: httpx.Client) -> None:
    event_id, seats = create_event_and_seats(client, ["C1"])
    seat_c1 = seats[0]["id"]

    r1 = client.post(
        f"/seats/{seat_c1}/lock",
        json={"holder_id": "holder-1", "ttl_seconds": 2},
    )
    assert r1.status_code == 201

    # Immediate second lock fails
    r2 = client.post(
        f"/seats/{seat_c1}/lock",
        json={"holder_id": "holder-2", "ttl_seconds": 60},
    )
    assert r2.status_code == 409

    time.sleep(2.5)

    # After TTL expires, holder-2 can acquire the lock
    r3 = client.post(
        f"/seats/{seat_c1}/lock",
        json={"holder_id": "holder-2", "ttl_seconds": 60},
    )
    assert r3.status_code == 201
    assert r3.json()["holder_id"] == "holder-2"

    seats_view = client.get(f"/events/{event_id}/seats").json()
    assert seats_view[0]["state"] == "HELD"
    assert seats_view[0]["holder_id"] == "holder-2"


def test_idempotent_lock_and_confirm_retries(client: httpx.Client) -> None:
    _, seats = create_event_and_seats(client, ["D1"])
    seat_d1 = seats[0]["id"]

    first_lock = client.post(
        f"/seats/{seat_d1}/lock",
        json={"holder_id": "carol", "ttl_seconds": 120},
    )
    assert first_lock.status_code == 201
    token = first_lock.json()["lock_token"]

    retry_lock = client.post(
        f"/seats/{seat_d1}/lock",
        json={"holder_id": "carol", "ttl_seconds": 120},
    )
    assert retry_lock.status_code == 201
    assert retry_lock.json()["lock_token"] == token

    first_confirm = client.post(
        f"/seats/{seat_d1}/confirm",
        json={"lock_token": token, "holder_id": "carol"},
    )
    assert first_confirm.status_code == 200
    assert first_confirm.json()["status"] == "CONFIRMED"

    retry_confirm = client.post(
        f"/seats/{seat_d1}/confirm",
        json={"lock_token": token, "holder_id": "carol"},
    )
    assert retry_confirm.status_code == 200
    assert retry_confirm.json()["status"] == "CONFIRMED"
