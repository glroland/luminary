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

    from app import chat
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

    from app import main as main_module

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
                "photos", "faces", "face_rejections", "individuals", "individual_groups", "tags", "photo_tags", "photo_notes",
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


def _run_and_wait(start, module, what, timeout=30.0, terminal=("completed", "error", "cancelled")):
    """Runs one of the worker's jobs the way the worker does -- its start
    function, then polling the module's progress until it reaches a terminal
    status (start_*() flips to "running" synchronously, so a terminal status
    here is always *this* run's). The API has no routes for these any more."""
    start()
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = module.progress.snapshot()
        if status["status"] in terminal:
            thread = getattr(module, "_thread", None)
            if thread is not None:
                thread.join(timeout=5)
            return status
        time.sleep(0.05)
    raise AssertionError(f"{what} did not finish in time: {status}")


def sync_and_wait(client=None, timeout=30.0):
    from app import sync

    return _run_and_wait(sync.start_sync, sync, "sync", timeout)


def refresh_and_wait(client=None, timeout=30.0):
    """The destructive "Full Face Refresh" (recognition.start_refresh(full=True)).
    For the incremental scope see test_recognition.py's own
    `_incremental_refresh_and_wait`."""
    from app import recognition

    return _run_and_wait(lambda: recognition.start_refresh(full=True), recognition, "face refresh", timeout)


def refresh_descriptions_and_wait(client=None, timeout=30.0, rescan=False):
    from app import enrich

    return _run_and_wait(lambda: enrich.start_refresh(rescan=rescan), enrich, "description refresh", timeout)


def refresh_locations_and_wait(client=None, timeout=30.0, rescan=False):
    from app import geocode

    return _run_and_wait(lambda: geocode.start_refresh(rescan=rescan), geocode, "location refresh", timeout)


def refresh_pets_and_wait(client=None, timeout=30.0, rescan=False):
    from app import pets

    return _run_and_wait(lambda: pets.start_refresh(rescan=rescan), pets, "pet backfill", timeout)


def refresh_trips_and_wait(client=None, timeout=30.0):
    from app import trips

    return _run_and_wait(trips.start_refresh, trips, "trips rebuild", timeout)
