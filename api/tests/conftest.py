import sys
import time
from pathlib import Path

import pytest
from PIL import Image

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


@pytest.fixture(autouse=True)
def _fresh_backend_connection(monkeypatch):
    """Every test starts with no cached photos-backend connection, and
    never does real DNS/TCP probing for an smb:// URI (backend_connection.py)."""
    from app import backend_connection

    backend_connection.reset()
    monkeypatch.setattr(backend_connection, "_probe_host", lambda host, port: None)
    yield
    backend_connection.stop()
    backend_connection.reset()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMINARY_PHOTOS_URI", str(tmp_path / "photos"))
    # Never trace a test run to a real MLflow server because the shell that
    # started it happens to have one configured (see tracing.py).
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    # Authentication is off unless a test turns it on (test_auth.py), whatever
    # the shell that started the run has set.
    for name in (
        "LUMINARY_AUTH_ENABLED",
        "LUMINARY_GUEST_MODE_ENABLED",
        "LUMINARY_ADMIN_PASSWORD",
        "LUMINARY_GUEST_PASSWORD",
        "LUMINARY_EDITOR_PASSWORD",
        "LUMINARY_SESSION_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    from app import auth as auth_module

    auth_module.reset_throttle()

    from app import chat, sync
    from app.database import get_connection
    from fastapi.testclient import TestClient

    from app.enrich import progress as description_progress
    from app.geocode import progress as location_progress
    from app.duplicates import progress as duplicate_progress
    from app.pets import progress as pet_progress
    from app.main import app
    from app.recognition import progress as refresh_progress
    from app.sync import progress as sync_progress
    from app.trips import progress as trip_progress

    # Sync (triggered by most tests that use this fixture) generates a
    # description per inserted/updated photo via chat.caption_image, which
    # calls chat._load_florence() -- left un-mocked, that downloads
    # Florence-2's real weights from HuggingFace on first use. Default it
    # to "not configured" here; tests that specifically exercise
    # description generation override this themselves via monkeypatch,
    # which layers on top and unwinds correctly at teardown either way.
    # (Tests that don't request this fixture, e.g. chat.py's own
    # _load_florence unit tests, are unaffected.)
    def _unconfigured():
        raise chat.ChatNotConfigured("Florence-2 not configured in tests")

    monkeypatch.setattr(chat, "_load_florence", _unconfigured)

    # A successful sync now also auto-triggers recognition.py's "Refresh
    # Faces" job (see sync.py's module docstring/_trigger_face_refresh).
    # Left un-mocked, every sync-exercising test below would also spin up a
    # real background face-matching run -- slow, and racy against this
    # fixture's own per-test progress reset/table cleanup just below.
    # Defaulted to a no-op here; the dedicated test(s) that exercise the
    # chaining itself (test_sync.py) restore/spy on the real call.
    monkeypatch.setattr(sync, "_trigger_face_refresh", lambda: None)

    # Pet detection (pet_detection.py) would load torchvision's real COCO
    # weights on the first synced photo. Off by default in tests; the ones
    # that exercise it turn it on and fake pet_detection.detect_pets.
    monkeypatch.setenv("LUMINARY_PET_DETECTION", "0")

    # people.tag_face/untag_face/delete_individual and sync's own Florence
    # pipeline now all call enrich.enrich_description() (see enrich.py),
    # which talks to the openai-compatible endpoint if LUMINARY_OPENAI_*
    # happen to already be set in the shell this test process inherited
    # from (e.g. a developer who also runs `make run-api` in the same
    # shell). Clear them here so every test gets a deterministic,
    # network-free "not configured" no-op by default, regardless of the
    # ambient environment; tests that specifically exercise enrichment
    # set these themselves via monkeypatch, which layers on top and
    # unwinds correctly at teardown either way -- same pattern as
    # chat._load_florence above.
    monkeypatch.delenv("LUMINARY_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LUMINARY_OPENAI_MODEL", raising=False)
    monkeypatch.delenv("LUMINARY_OPENAI_BASE_URL", raising=False)

    # The lifespan kicks off database.backfill_data() on a background
    # thread; left running, it could touch rows a test inserts right after
    # the cleanup below (e.g. flip face_detection_done before the test
    # asserts its pre-backfill value). Tests that exercise the backfill
    # call database.backfill_data() directly instead.
    from app import main as main_module

    monkeypatch.setattr(main_module, "start_backfill", lambda: None)
    # No background connect/keepalive thread per test; tests drive
    # backend_connection directly (test_backend_connection.py).
    monkeypatch.setattr(main_module.backend_connection, "start", lambda: None)

    from app import jobs as jobs_module

    jobs_module.reset()
    sync_progress.reset()
    refresh_progress.reset()
    description_progress.reset()
    location_progress.reset()
    pet_progress.reset()
    duplicate_progress.reset()
    trip_progress.reset()

    with TestClient(app) as test_client:
        # There's no per-test throwaway SQLite file anymore -- tests share
        # one real Postgres database, the `luminary-unittest` one `make db`
        # provisions and `make test-api` points LUMINARY_DATABASE_* at (see
        # config.py/README/Makefile) -- distinct from the `luminary-dev`
        # database `make run-api` uses, so running tests doesn't wipe your
        # locally-indexed dev photos. The app's startup lifespan (just run
        # by entering the `with` block above) has already created the
        # tables if they didn't exist; empty them here for isolation
        # between tests.
        # No reranker in tests unless one opts in (it would download a model).
        monkeypatch.setenv("LUMINARY_RERANKER_MODEL", "")
        with get_connection() as conn:
            # DELETE rather than TRUNCATE: TRUNCATE takes seconds on these
            # near-empty tables against a remote server, on every test. There
            # are no foreign keys, so order doesn't matter.
            for table in (
                "photos", "faces", "face_rejections", "individuals", "individual_groups", "tags", "photo_tags",
                "photo_embeddings", "homes", "trips", "trip_photos", "trip_exclusions", "albums", "album_photos",
                "album_tags", "album_individuals", "album_tokens",
            ):
                conn.execute(f"DELETE FROM {table}")
            conn.commit()
        yield test_client


def write_image(path, size=(10, 10), color="red", exif=None):
    """Write a JPEG directly onto the (simulated) photos backend, as if it
    had always been there -- the API has no write path of its own to put a
    photo there."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, color=color)
    if exif is not None:
        image.save(path, "JPEG", exif=exif)
    else:
        image.save(path, "JPEG")


def sync_and_wait(client, timeout=30.0):
    client.post("/api/sync")
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/sync/status").json()
        # start_sync() flips status to "running" synchronously before the
        # POST even returns (see sync.py's try_start()), so only a genuine
        # terminal status here means *this* sync is actually done.
        if status["status"] in ("completed", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"sync did not finish in time: {status}")


def refresh_and_wait(client, timeout=30.0):
    """Same polling pattern as sync_and_wait, for recognition.py's
    destructive "Full Face Refresh" job (POST /api/faces/refresh?full=true)
    -- the management page's danger-zone button. For the non-destructive,
    incremental scope (the management page's own "Refresh Faces" button,
    and what sync.py's post-sync trigger always uses), see
    test_recognition.py's own `_incremental_refresh_and_wait`."""
    client.post("/api/faces/refresh", params={"full": "true"})
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/faces/refresh/status").json()
        if status["status"] in ("completed", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"face refresh did not finish in time: {status}")


def refresh_descriptions_and_wait(client, timeout=30.0):
    """Same polling pattern as sync_and_wait, for enrich.py's "Refresh
    Descriptions" job (POST /api/descriptions/refresh)."""
    client.post("/api/descriptions/refresh")
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/descriptions/refresh/status").json()
        if status["status"] in ("completed", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"description refresh did not finish in time: {status}")


def refresh_locations_and_wait(client, timeout=30.0):
    """Same polling pattern as sync_and_wait, for geocode.py's "Refresh
    Locations" job (POST /api/locations/refresh)."""
    client.post("/api/locations/refresh")
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/locations/refresh/status").json()
        if status["status"] in ("completed", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"location refresh did not finish in time: {status}")


def refresh_pets_and_wait(client, timeout=30.0, rescan=False):
    """Same polling pattern as sync_and_wait, for pets.py's "Detect Pets"
    backfill job (POST /api/pets/refresh). Waits for any terminal status."""
    client.post("/api/pets/refresh", params={"rescan": "true"} if rescan else None)
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/pets/refresh/status").json()
        if status["status"] in ("completed", "error", "cancelled"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"pet backfill did not finish in time: {status}")


def refresh_trips_and_wait(client, timeout=30.0):
    """Same polling pattern as sync_and_wait, for trips.py's "Rebuild trips"
    job (POST /api/trips/refresh)."""
    client.post("/api/trips/refresh")
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = client.get("/api/trips/refresh/status").json()
        if status["status"] in ("completed", "error", "cancelled"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"trips rebuild did not finish in time: {status}")
