import threading
import time

import pytest

from app import enrich, jobs
from app.database import get_connection


def _insert_photos(count):
    with get_connection() as conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) "
                "VALUES (%s, %s, 'image/jpeg', 1, '2024-01-01T00:00:00')",
                (f"photo-{i}", f"{i}.jpg"),
            )
        conn.commit()


def _wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


@pytest.fixture
def held_description_job(client, monkeypatch):
    """A description refresh that blocks inside its first photos until the
    test opens the gate, so the job can be observed (and cancelled) while
    it is genuinely in flight."""
    _insert_photos(60)
    gate = threading.Event()

    def blocked(photo_id):
        gate.wait(10)
        return True

    monkeypatch.setattr(enrich, "enrich_description", blocked)
    yield gate
    gate.set()
    _wait_for(lambda: jobs.snapshot()["active"] is None)


def test_jobs_status_is_idle_by_default(client):
    body = client.get("/api/jobs").json()
    assert body["active"] is None
    assert body["cancelling"] is False
    # The duplicate search is the only job the API still reports.
    assert set(body) == {"active", "cancelling", "duplicates"}
    assert body["duplicates"]["status"] == "idle"


def test_the_worker_jobs_have_no_api_routes(client):
    for method, path in (
        ("post", "/api/sync"),
        ("get", "/api/sync/status"),
        ("post", "/api/faces/refresh"),
        ("get", "/api/faces/refresh/status"),
        ("post", "/api/descriptions/refresh"),
        ("post", "/api/locations/refresh"),
        ("post", "/api/pets/refresh"),
        ("post", "/api/trips/refresh"),
    ):
        assert getattr(client, method)(path).status_code in (404, 405), path


def test_running_job_holds_the_slot_and_blocks_every_other_job(client, held_description_job):
    from app import geocode, recognition, sync

    enrich.start_refresh()
    assert jobs.snapshot()["active"] == "descriptions"
    assert enrich.progress.snapshot()["status"] == "running"

    # Same job again, and every other kind, are refused.
    for start in (enrich.start_refresh, geocode.start_refresh, sync.start_sync, recognition.start_refresh):
        with pytest.raises(jobs.JobBusy) as excinfo:
            start()
        assert excinfo.value.active == "descriptions"


def test_cancel_stops_the_job_and_frees_the_claim(client, held_description_job):
    from app import geocode

    enrich.start_refresh()

    assert jobs.request_cancel() is True
    assert jobs.snapshot() == {"active": "descriptions", "cancelling": True}

    # Still held (and still refusing others) until the job has really stopped.
    with pytest.raises(jobs.JobBusy):
        geocode.start_refresh()

    held_description_job.set()
    _wait_for(lambda: jobs.snapshot()["active"] is None)

    assert jobs.snapshot()["cancelling"] is False
    status = enrich.progress.snapshot()
    assert status["status"] == "cancelled"
    assert status["processed"] < 60

    # Ready to run something else again.
    geocode.start_refresh()
    _wait_for(lambda: geocode.progress.snapshot()["status"] == "completed")


def test_cancel_with_nothing_running_is_harmless(client):
    from app import geocode

    body = client.post("/api/jobs/cancel").json()
    assert body["active"] is None
    assert body["cancelling"] is False
    # ...and a flag left over from that doesn't cancel the next job.
    geocode.start_refresh()
    _wait_for(lambda: geocode.progress.snapshot()["status"] == "completed")


def test_cancelled_sync_skips_the_delete_missing_step(client, tmp_path):
    import asyncio

    from app import sync
    from conftest import sync_and_wait, write_image

    photos = tmp_path / "photos"
    write_image(photos / "keep.jpg")
    write_image(photos / "gone.jpg")
    sync_and_wait(client)

    (photos / "gone.jpg").unlink()

    # Run the sync body directly with a cancel already requested.
    jobs.try_claim(jobs.SYNC)
    jobs.request_cancel()
    sync.progress.try_start()
    asyncio.run(sync._run_sync())

    # Cancelled runs finish without the destructive reconcile...
    status = sync.progress.snapshot()
    assert status["status"] == "cancelled"
    with get_connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM photos").fetchone()["n"] == 2
    # ...and release the claim.
    assert jobs.snapshot()["active"] is None

    # A normal sync afterwards does remove it.
    sync_and_wait(client)
    with get_connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM photos").fetchone()["n"] == 1
