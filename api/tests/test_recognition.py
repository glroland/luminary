import io
import time
import uuid

import numpy as np
import pytest
from PIL import Image

from app import recognition
from app.database import get_connection
from conftest import refresh_and_wait, sync_and_wait, write_image

FACE_BOX = {"x1": 1.0, "y1": 1.0, "x2": 9.0, "y2": 9.0}


def _incremental_refresh_and_wait(timeout=5.0):
    """Same polling shape as conftest.refresh_and_wait, but calls
    recognition.start_refresh() directly with full=False (the default) --
    the incremental, non-destructive path sync.py's own post-sync trigger,
    and the management page's own "Refresh Faces" button, both use (the
    latter via POST /api/faces/refresh with no `full` param, or
    `full=false` explicitly -- see routers/faces.py). This helper bypasses
    the HTTP layer entirely so these tests don't depend on that routing;
    conftest.refresh_and_wait is the HTTP-level equivalent for the
    destructive `full=true` scope specifically."""
    recognition.start_refresh()
    deadline = time.monotonic() + timeout
    status = {}
    while time.monotonic() < deadline:
        status = recognition.progress.snapshot()
        if status["status"] in ("completed", "error"):
            return status
        time.sleep(0.05)
    raise AssertionError(f"incremental face refresh did not finish in time: {status}")


def _solid_color_embed(image, box=None):
    """Deterministic stand-in for the real facenet-pytorch model: the
    average color of the (solid-color, in these tests) image, as a 3-d
    vector. Two faces cropped from same-colored test photos embed
    identically; different colors embed as different/orthogonal vectors --
    enough to exercise the real matching/threshold/mean-pooling logic
    without downloading or running any real model."""
    r, g, b = image.convert("RGB").resize((1, 1)).getpixel((0, 0))
    return [float(r), float(g), float(b)]


def _solid_jpeg_bytes(color):
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buffer, "JPEG")
    return buffer.getvalue()


def _sync_two_photos(client, tmp_path, monkeypatch, color_a, color_b):
    from app import chat, face_detection

    monkeypatch.setattr(chat, "caption_image", lambda image: "a person")
    monkeypatch.setattr(face_detection, "detect_faces", lambda image: [FACE_BOX])
    monkeypatch.setattr(recognition, "_embed", _solid_color_embed)

    write_image(tmp_path / "photos" / "a.jpg", size=(20, 20), color=color_a)
    write_image(tmp_path / "photos" / "b.jpg", size=(20, 20), color=color_b)
    sync_and_wait(client)

    photos = {p["filename"]: p["id"] for p in client.get("/api/photos").json()["photos"]}
    face_a = client.get(f"/api/photos/{photos['a.jpg']}/faces").json()["faces"][0]
    face_b = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    return photos, face_a, face_b


def test_backfill_data_backfills_tag_source_for_pre_existing_tags(client):
    """A face tagged before tag_source existed has person_id set but
    tag_source NULL -- database.backfill_data() (run on a background thread
    after every startup) must backfill tag_source='manual' for it, or
    recognition._reference_embeddings() (which only considers
    tag_source='manual' faces) would never see it, silently leaving
    "Refresh Faces" with nothing to match against."""
    from app.database import backfill_data, get_connection

    person_id = client.post("/api/individuals", json={"name": "Rita"}).json()["id"]
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) VALUES (%s, %s, %s, %s, %s)",
            ("photo-y", "y.jpg", "image/jpeg", 1, "2024-01-01T00:00:00"),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id) VALUES (%s, %s, 0, 0, 1, 1, %s)",
            ("face-y", "photo-y", person_id),
        )
        conn.commit()

    faces_before = client.get("/api/photos/photo-y/faces").json()["faces"]
    assert faces_before[0]["tag_source"] is None

    backfill_data()

    faces_after = client.get("/api/photos/photo-y/faces").json()["faces"]
    assert faces_after[0]["tag_source"] == "manual"


def test_backfill_data_backfills_face_detection_done_from_existing_faces(client):
    """A photo indexed before `face_detection_done` existed has the column
    at its blanket FALSE default regardless of whether detection actually
    ran for it before -- database.backfill_data() must backfill it to TRUE for
    any such photo that already has at least one row in `faces` (clear
    evidence detection already ran), and leave it FALSE for a photo with
    none, rather than forcing every already-indexed, face-bearing photo
    through a pointless redetect on the next sync."""
    from app.database import backfill_data, get_connection

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) VALUES (%s, %s, %s, %s, %s)",
            ("photo-with-face", "with-face.jpg", "image/jpeg", 1, "2024-01-01T00:00:00"),
        )
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) VALUES (%s, %s, %s, %s, %s)",
            ("photo-without-face", "without-face.jpg", "image/jpeg", 1, "2024-01-01T00:00:00"),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2) VALUES (%s, %s, 0, 0, 1, 1)",
            ("face-z", "photo-with-face"),
        )
        conn.commit()

    def _face_detection_done(photo_id: str) -> bool:
        with get_connection() as conn:
            row = conn.execute("SELECT face_detection_done FROM photos WHERE id = %s", (photo_id,)).fetchone()
        return row["face_detection_done"]

    assert _face_detection_done("photo-with-face") is False
    assert _face_detection_done("photo-without-face") is False

    backfill_data()

    assert _face_detection_done("photo-with-face") is True
    assert _face_detection_done("photo-without-face") is False


def test_backfill_data_processes_every_batch(client, monkeypatch):
    """backfill_data() commits in batches of BACKFILL_BATCH_SIZE so a large
    library's first run neither holds one huge transaction nor loses all
    progress if interrupted -- it must keep going until every matching row
    is done, not stop after the first batch."""
    from app import database
    from app.database import backfill_data, get_connection

    monkeypatch.setattr(database, "BACKFILL_BATCH_SIZE", 2)
    with get_connection() as conn:
        for i in range(5):
            conn.execute(
                "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) VALUES (%s, %s, %s, %s, %s)",
                (f"photo-{i}", f"{i}.jpg", "image/jpeg", 1, "2024-01-01T00:00:00"),
            )
            conn.execute(
                "INSERT INTO faces (id, photo_id, x1, y1, x2, y2) VALUES (%s, %s, 0, 0, 1, 1)",
                (f"face-{i}", f"photo-{i}"),
            )
        conn.commit()

    backfill_data()

    with get_connection() as conn:
        remaining = conn.execute("SELECT COUNT(*) AS n FROM photos WHERE NOT face_detection_done").fetchone()["n"]
    assert remaining == 0


def test_api_startup_runs_no_backfill(monkeypatch):
    """Row-level backfills are the worker's first step (worker.py); the API
    starts with schema only and no background data work."""
    from fastapi.testclient import TestClient

    from app import database, main as main_module

    calls = []
    monkeypatch.setattr(database, "backfill_data", lambda: calls.append(1))
    monkeypatch.setattr(main_module.backend_connection, "start", lambda: None)
    assert not hasattr(main_module, "start_backfill")
    with TestClient(main_module.app) as test_client:
        assert test_client.get("/api/health").status_code == 200
    assert calls == []


def test_refresh_status_defaults_to_idle(client):
    status = recognition.progress.snapshot()
    assert status == {"status": "idle", "processed": 0, "total": 0, "matched": 0, "error": None, "full": False}


def test_refresh_with_no_manual_tags_does_nothing(client, tmp_path, monkeypatch):
    _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")

    status = _incremental_refresh_and_wait()
    assert status["status"] == "completed"
    assert status["matched"] == 0
    assert status["total"] == 2  # both faces are candidates; nothing to match them against yet


def test_refresh_auto_tags_a_similar_untagged_face(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")

    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})

    status = _incremental_refresh_and_wait()
    assert status["status"] == "completed"
    assert status["total"] == 1  # face_a is no longer a candidate; only face_b is
    assert status["matched"] == 1

    updated_b = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert updated_b["id"] == face_b["id"]
    assert updated_b["person_id"] == person_id
    assert updated_b["tag_source"] == "auto"

    tagged_faces = client.get(f"/api/individuals/{person_id}/faces").json()["faces"]
    assert {(f["id"], f["tag_source"]) for f in tagged_faces} == {
        (face_a["id"], "manual"),
        (face_b["id"], "auto"),
    }

    # The auto match also gets a thumbnail, same as a manual tag.
    assert client.get(f"/api/faces/{face_b['id']}/thumbnail").status_code == 200


def test_refresh_triggers_description_enrichment_only_for_photos_it_auto_tagged(client, tmp_path, monkeypatch):
    from app import enrich

    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})

    calls = []
    monkeypatch.setattr(enrich, "enrich_description", lambda pid: calls.append(pid))

    status = _incremental_refresh_and_wait()
    assert status["matched"] == 1

    # Only b.jpg had a face auto-tagged by this run -- a.jpg's manual tag
    # (above, before the spy was installed) must not show up here.
    assert calls == [photos["b.jpg"]]


def test_refresh_backfills_a_missing_thumbnail_on_a_pre_existing_manual_tag(client, tmp_path, monkeypatch):
    """A face tagged before faces.thumbnail existed has person_id/
    tag_source='manual' set but thumbnail still NULL -- simulated here by
    inserting that row directly rather than going through tag_face (which
    always sets thumbnail today). Refresh must backfill it before it can
    be used as a reference, or this individual could never be auto-matched
    against no matter the threshold."""
    monkeypatch.setattr(recognition, "_embed", _solid_color_embed)

    write_image(tmp_path / "photos" / "a.jpg", size=(20, 20), color="red")
    write_image(tmp_path / "photos" / "b.jpg", size=(20, 20), color="red")
    sync_and_wait(client)  # metadata only -- florence unconfigured by default, no faces detected via sync

    photos = {p["filename"]: p["id"] for p in client.get("/api/photos").json()["photos"]}
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id, tag_source) "
            "VALUES (%s, %s, 1, 1, 9, 9, %s, 'manual')",
            ("face-a", photos["a.jpg"], person_id),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2) VALUES (%s, %s, 1, 1, 9, 9)",
            ("face-b", photos["b.jpg"]),
        )
        conn.commit()

    assert client.get("/api/faces/face-a/thumbnail").status_code == 404  # pre-existing-tag style: no thumbnail yet

    status = _incremental_refresh_and_wait()
    assert status["matched"] == 1

    assert client.get("/api/faces/face-a/thumbnail").status_code == 200  # backfilled
    updated_b = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert updated_b["person_id"] == person_id
    assert updated_b["tag_source"] == "auto"


def test_refresh_logs_the_closest_unmatched_candidate_when_nothing_matches(client, tmp_path, monkeypatch, caplog):
    import logging

    # Not orthogonal (unlike the "does not match a dissimilar face" test
    # below) -- a middling cosine similarity, deliberately below the
    # default threshold but not near zero, so there's an actual near-miss
    # to report rather than a clean non-match.
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", (50, 240, 10))
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})

    with caplog.at_level(logging.INFO, logger="app.recognition"):
        status = _incremental_refresh_and_wait()

    assert status["matched"] == 0
    # Names the photo *filename* and individual *name* -- not just
    # face_id/person_id UUIDs an operator would otherwise have to go
    # resolve by hand to know what to actually go look at.
    assert any(
        "closest unmatched candidate" in record.message
        and face_b["id"] in record.message
        and "b.jpg" in record.message
        and "Alice" in record.message
        for record in caplog.records
    )


def test_refresh_does_not_match_a_dissimilar_face(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "blue")

    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})

    status = _incremental_refresh_and_wait()
    assert status["matched"] == 0

    still_untagged = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert still_untagged["person_id"] is None
    assert still_untagged["tag_source"] is None


def test_refresh_never_overwrites_an_existing_tag(client, tmp_path, monkeypatch):
    # Both faces are the same color (would otherwise clearly match), but
    # face_b is already manually tagged to a *different* person before
    # refresh runs. Incremental (full=False) on purpose -- this tests the
    # matching algorithm's own invariant 1, which the button's full=True
    # redetect/purge would make moot (it discards both tags outright
    # before matching even starts -- see the full-refresh tests below).
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")

    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    bob = client.post("/api/individuals", json={"name": "Bob"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})
    client.post(f"/api/faces/{face_b['id']}/tag", json={"person_id": bob})

    status = _incremental_refresh_and_wait()
    assert status["total"] == 0  # neither face is a candidate -- both already tagged
    assert status["matched"] == 0

    unchanged = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert unchanged["person_id"] == bob
    assert unchanged["tag_source"] == "manual"


def test_refresh_button_redetects_every_photo_and_purges_every_tag(client, tmp_path, monkeypatch):
    # The button (routers/faces.py -> start_refresh(full=True)) re-detects
    # faces for every indexed photo against the current detection settings
    # first, which -- via storage.replace_faces -- discards *every* tag on
    # the old faces, manual or auto, along with the stale boxes themselves
    # (fresh ids). This is the explicitly-requested, destructive behavior:
    # a face box detected under the old sensitivity is stale, and a tag
    # pointing at it is exactly as stale.
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})

    status = refresh_and_wait(client)
    assert status["status"] == "completed"
    # Both photos' faces were redetected (mocked to always find exactly
    # one face each -- see FACE_BOX/_sync_two_photos) and are now fresh,
    # untagged candidates; nothing matched because the manual tag that
    # would have served as a reference was purged along with its box
    # before matching ever ran.
    assert status["total"] == 2
    assert status["matched"] == 0

    redetected_a = client.get(f"/api/photos/{photos['a.jpg']}/faces").json()["faces"][0]
    redetected_b = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert redetected_a["id"] != face_a["id"]  # fresh id -- the old box/tag is gone
    assert redetected_a["person_id"] is None
    assert redetected_a["tag_source"] is None
    assert redetected_b["id"] != face_b["id"]
    assert redetected_b["person_id"] is None


def test_refresh_button_regenerates_descriptions_for_every_photo_that_lost_a_tag(client, tmp_path, monkeypatch):
    from app import enrich

    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})

    calls = []
    monkeypatch.setattr(enrich, "enrich_description", lambda pid: calls.append(pid))

    refresh_and_wait(client)

    # Only a.jpg had a tagged face before the purge -- b.jpg never had one,
    # so there's nothing there for "who's in this photo" to invalidate.
    assert calls == [photos["a.jpg"]]


def test_refresh_button_fails_without_touching_any_data_when_detection_not_configured(client, tmp_path, monkeypatch):
    from app import face_detection

    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})

    def _raise():
        raise face_detection.FaceDetectionNotConfigured("simulated missing dependency")

    monkeypatch.setattr(face_detection, "ensure_configured", _raise)

    status = refresh_and_wait(client)
    assert status["status"] == "error"

    # Nothing was touched -- the preflight check must fail before any
    # photo's faces are wiped, not discover the missing dependency
    # photo-by-photo after some have already been replaced with nothing.
    unchanged = client.get(f"/api/photos/{photos['a.jpg']}/faces").json()["faces"][0]
    assert unchanged["id"] == face_a["id"]
    assert unchanged["person_id"] == alice
    assert unchanged["tag_source"] == "manual"


def test_sync_triggered_refresh_does_not_redetect_or_purge(client, tmp_path, monkeypatch):
    # sync.py's own post-sync trigger calls recognition.start_refresh()
    # with no args (full=False) -- unlike the button, it must leave
    # existing faces/tags completely alone, only matching still-untagged
    # candidates.
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})

    status = _incremental_refresh_and_wait()
    assert status["status"] == "completed"
    assert status["matched"] == 1  # face_b auto-tagged against face_a's reference

    unchanged_a = client.get(f"/api/photos/{photos['a.jpg']}/faces").json()["faces"][0]
    assert unchanged_a["id"] == face_a["id"]  # same id -- never redetected
    assert unchanged_a["person_id"] == alice
    assert unchanged_a["tag_source"] == "manual"


def test_redetect_photo_faces_leaves_existing_faces_alone_when_original_cannot_be_read(client, monkeypatch):
    from app import storage

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at) VALUES (%s, %s, %s, %s, %s)",
            ("photo-missing", "missing.jpg", "image/jpeg", 1, "2024-01-01T00:00:00"),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2) VALUES (%s, %s, 1, 1, 9, 9)",
            ("face-missing", "photo-missing"),
        )
        conn.commit()

    monkeypatch.setattr(storage, "read_original_bytes", lambda metadata: None)

    result = recognition._redetect_photo_faces({"id": "photo-missing", "filename": "missing.jpg"})

    assert result is None
    still_there = client.get("/api/photos/photo-missing/faces").json()["faces"]
    assert [f["id"] for f in still_there] == ["face-missing"]


def test_reference_embeddings_only_use_manually_tagged_faces(client, tmp_path, monkeypatch):
    monkeypatch.setattr(recognition, "_embed", _solid_color_embed)
    person_id = client.post("/api/individuals", json={"name": "Quinn"}).json()["id"]
    write_image(tmp_path / "photos" / "red.jpg", size=(20, 20), color=(255, 0, 0))
    write_image(tmp_path / "photos" / "blue.jpg", size=(20, 20), color=(0, 0, 255))

    with get_connection() as conn:
        # The auto match must NOT be averaged into the reference.
        for name, source in (("red", "manual"), ("blue", "auto")):
            conn.execute(
                "INSERT INTO photos (id, filename, content_type, size_bytes) VALUES (%s, %s, 'image/jpeg', 1)",
                (name, f"{name}.jpg"),
            )
            conn.execute(
                "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id, tag_source) "
                "VALUES (%s, %s, 0, 0, 10, 10, %s, %s)",
                (name, name, person_id, source),
            )
        conn.commit()

    embeddings = recognition._reference_embeddings()
    assert embeddings.keys() == {person_id}
    # JPEG is lossy, so approximately.
    assert list(embeddings[person_id]) == pytest.approx([255.0, 0.0, 0.0], abs=2.0)


def test_mean_embedding_pools_multiple_manually_tagged_faces():
    assert recognition._mean_embedding([[1.0, 0.0], [3.0, 2.0]]) == [2.0, 1.0]


def test_cosine_similarity():
    assert recognition._cosine_similarity([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert recognition._cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0
    assert recognition._cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


def _rejections():
    with get_connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM face_rejections").fetchall()]


def _auto_tag_face_b(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})
    assert _incremental_refresh_and_wait()["matched"] == 1
    return photos, face_a, face_b, alice


def test_untagging_an_auto_match_records_a_rejection_that_blocks_the_next_refresh(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)

    assert client.delete(f"/api/faces/{face_b['id']}/tag").status_code in (200, 204)

    (rejection,) = _rejections()
    assert rejection["person_id"] == alice
    assert rejection["photo_id"] == photos["b.jpg"]
    assert rejection["match_confidence"] is not None
    assert rejection["rejected_at_threshold"] == pytest.approx(0.37)
    assert rejection["last_vetoed_at"] is None

    status = _incremental_refresh_and_wait()
    assert status["matched"] == 0
    face = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert face["person_id"] is None

    (rejection,) = _rejections()
    assert rejection["last_vetoed_at"] is not None
    assert rejection["last_vetoed_score"] is not None


def test_rejections_can_be_listed_viewed_and_deleted(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")

    listed = client.get(f"/api/individuals/{alice}/rejections").json()["faces"]
    assert len(listed) == 1
    assert listed[0]["photo_id"] == photos["b.jpg"]
    rejection_id = listed[0]["id"]

    thumbnail = client.get(f"/api/rejections/{rejection_id}/thumbnail")
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"] == "image/jpeg"

    assert client.delete(f"/api/rejections/{rejection_id}").status_code == 204
    assert client.get(f"/api/individuals/{alice}/rejections").json() == {"faces": []}
    assert _rejections() == []

    # With the rejection gone, the next refresh may match the face again.
    status = _incremental_refresh_and_wait()
    assert status["matched"] == 1


def test_rejection_endpoints_404_for_unknown_ids(client):
    assert client.get("/api/individuals/nope/rejections").status_code == 404
    assert client.get("/api/rejections/nope/thumbnail").status_code == 404
    assert client.delete("/api/rejections/nope").status_code == 404


def test_untagging_a_manual_tag_records_no_rejection(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})
    client.delete(f"/api/faces/{face_a['id']}/tag")
    assert _rejections() == []


def test_a_rejection_of_a_person_only_blocks_the_same_box(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")
    # Simulate a re-detect: the same face now has a new id and a different box.
    with get_connection() as conn:
        conn.execute(
            "UPDATE faces SET id = %s, x1 = 2, y1 = 2, x2 = 8, y2 = 8 WHERE id = %s",
            (str(uuid.uuid4()), face_b["id"]),
        )
        conn.execute("UPDATE face_rejections SET x1 = 100, y1 = 100, x2 = 110, y2 = 110")
        conn.commit()

    assert _incremental_refresh_and_wait()["matched"] == 1  # looking alike isn't enough to veto a person


def test_manually_tagging_a_rejected_face_removes_the_rejection(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")
    assert len(_rejections()) == 1

    client.post(f"/api/faces/{face_b['id']}/tag", json={"person_id": alice})
    assert _rejections() == []


def test_deleting_an_individual_removes_their_rejections(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")
    client.delete(f"/api/individuals/{alice}")
    assert _rejections() == []


def test_deleting_a_photo_removes_its_rejections(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")
    client.delete(f"/api/photos/{photos['b.jpg']}")
    assert _rejections() == []


def test_veto_falls_through_to_the_next_best_individual(client, tmp_path, monkeypatch):
    photos, face_a, face_b, alice = _auto_tag_face_b(client, tmp_path, monkeypatch)
    client.delete(f"/api/faces/{face_b['id']}/tag")
    # Bob's reference is also red-ish, so he's an acceptable runner-up.
    bob = client.post("/api/individuals", json={"name": "Bob"}).json()["id"]
    write_image(tmp_path / "photos" / "c.jpg", size=(20, 20), color="red")
    sync_and_wait(client)
    c_id = {p["filename"]: p["id"] for p in client.get("/api/photos").json()["photos"]}["c.jpg"]
    face_c = client.get(f"/api/photos/{c_id}/faces").json()["faces"][0]
    client.post(f"/api/faces/{face_c['id']}/tag", json={"person_id": bob})

    _incremental_refresh_and_wait()
    face = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert face["person_id"] == bob


# --- embedding cache (faces.embedding) -------------------------------------


def _count_embeds_and_reads(monkeypatch):
    from app import storage

    calls = {"embed": 0, "read": 0}
    real_read = storage.read_original_bytes

    def counting_embed(image, box):
        calls["embed"] += 1
        return _solid_color_embed(image)

    def counting_read(photo):
        calls["read"] += 1
        return real_read(photo)

    monkeypatch.setattr(recognition, "_embed", counting_embed)
    monkeypatch.setattr(storage, "read_original_bytes", counting_read)
    return calls


def test_refresh_caches_an_unmatched_faces_embedding_and_skips_it_next_time(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "blue")
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})
    # tag_face's crop finished (TestClient runs the background task); count from here.
    calls = _count_embeds_and_reads(monkeypatch)

    assert _incremental_refresh_and_wait()["matched"] == 0
    assert calls["embed"] >= 2  # the reference, and the unmatched candidate
    with get_connection() as conn:
        row = conn.execute("SELECT embedding, embedding_model FROM faces WHERE id = %s", (face_b["id"],)).fetchone()
    assert row["embedding"] is not None and row["embedding_model"] == recognition._embedder_id("person")

    embeds_after_first, reads_after_first = calls["embed"], calls["read"]
    assert _incremental_refresh_and_wait()["matched"] == 0
    # Reference and candidate are both cached: no model call, no original read.
    assert calls["embed"] == embeds_after_first
    assert calls["read"] == reads_after_first


def test_a_cached_face_that_now_matches_is_tagged_with_a_thumbnail(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "blue")
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})
    assert _incremental_refresh_and_wait()["matched"] == 0

    calls = _count_embeds_and_reads(monkeypatch)
    monkeypatch.setattr(recognition, "_match_threshold", lambda kind: -1.0)
    monkeypatch.setattr(recognition, "_reject_threshold", lambda kind: 2.0)
    assert _incremental_refresh_and_wait()["matched"] == 1

    tagged = client.get(f"/api/photos/{photos['b.jpg']}/faces").json()["faces"][0]
    assert tagged["person_id"] == person_id and tagged["tag_source"] == "auto"
    assert client.get(f"/api/faces/{face_b['id']}/thumbnail").status_code == 200
    assert calls["embed"] == 0  # reference and candidate both came from the cache


def test_a_cached_embedding_from_another_embedder_is_recomputed(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "blue")
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})
    assert _incremental_refresh_and_wait()["matched"] == 0

    calls = _count_embeds_and_reads(monkeypatch)
    monkeypatch.setattr(recognition, "_embedder_id", lambda kind: "some-other-model")
    assert _incremental_refresh_and_wait()["matched"] == 0
    assert calls["embed"] == 2  # reference + the candidate, recomputed
    with get_connection() as conn:
        row = conn.execute("SELECT embedding_model FROM faces WHERE id = %s", (face_b["id"],)).fetchone()
    assert row["embedding_model"] == "some-other-model"


def test_rank_references_matches_the_pure_python_cosine():
    refs = {"a": [1.0, 0.0, 0.0], "b": [0.0, 2.0, 0.0], "c": [1.0, 1.0, 0.0]}
    ids, matrix = recognition._reference_matrix(refs)
    ranked = recognition._rank_references([1.0, 0.5, 0.0], ids, matrix)
    assert [person for person, _ in ranked] == ["c", "a", "b"]
    for person, score in ranked:
        assert score == pytest.approx(recognition._cosine_similarity([1.0, 0.5, 0.0], refs[person]))
    assert recognition._rank_references([0.0, 0.0, 0.0], ids, matrix)[0][1] == 0.0


# --- the veto rules, one at a time -----------------------------------------

_BOX = {"x1": 0, "y1": 0, "x2": 100, "y2": 100}
_ELSEWHERE = {"x1": 500, "y1": 500, "x2": 600, "y2": 600}


def _rejected(embedding, photo_id="other", box=_ELSEWHERE):
    return {"id": "r", "photo_id": photo_id, "embedding": embedding, **box}


def _reason(rejection, rules, positive_score=0.9, reject_threshold=0.7):
    candidate = {"photo_id": "p", **_BOX}
    veto = recognition._veto_reason(candidate, [1.0, 0.0], positive_score, [rejection], reject_threshold, rules)
    return veto[0] if veto else None


def test_same_box_rule_needs_the_same_photo_and_place():
    rules = frozenset({recognition.SAME_BOX})
    unlike = [0.0, 1.0]
    assert _reason(_rejected(unlike, "p", _BOX), rules) == "same box as a rejected face"
    assert _reason(_rejected(unlike, "p", _ELSEWHERE), rules) is None
    assert _reason(_rejected(unlike, "other", _BOX), rules) is None
    assert _reason(_rejected(unlike, "p", _BOX), recognition.ALL_VETO_RULES - rules) is None


def test_near_duplicate_rule_uses_the_reject_threshold():
    rules = frozenset({recognition.NEAR_DUPLICATE})
    assert _reason(_rejected([1.0, 0.0]), rules) == "near-duplicate of a rejected face"
    assert _reason(_rejected([0.6, 0.8]), rules) is None
    assert _reason(_rejected([1.0, 0.0]), recognition.ALL_VETO_RULES - rules, positive_score=1.1) is None


def test_closer_than_reference_rule_compares_with_the_reference_score():
    rules = frozenset({recognition.CLOSER_THAN_REFERENCE})
    halfway = _rejected([0.6, 0.8])  # scores 0.6, under the reject threshold
    assert _reason(halfway, rules, positive_score=0.5) == "closer to a rejected face than to the reference"
    assert _reason(halfway, rules, positive_score=0.65) is None
    assert _reason(halfway, recognition.ALL_VETO_RULES - rules, positive_score=0.5) is None


def test_refresh_leaves_an_existing_auto_tag_alone(client, tmp_path, monkeypatch):
    # face_b looks exactly like Alice but carries an auto tag for Bob: a run
    # that re-judged tags would move it.
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    bob = client.post("/api/individuals", json={"name": "Bob"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": alice})
    with get_connection() as conn:
        conn.execute(
            "UPDATE faces SET person_id = %s, tag_source = 'auto', match_confidence = 0.41 WHERE id = %s",
            (bob, face_b["id"]),
        )
        conn.commit()

    assert _incremental_refresh_and_wait()["total"] == 0

    with get_connection() as conn:
        row = conn.execute(
            "SELECT person_id, tag_source, match_confidence FROM faces WHERE id = %s", (face_b["id"],)
        ).fetchone()
    assert (row["person_id"], row["tag_source"], row["match_confidence"]) == (bob, "auto", 0.41)


# --- faces with no landmarks -----------------------------------------------


def test_a_face_with_no_landmarks_is_never_matched_and_is_read_once(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]
    client.post(f"/api/faces/{face_a['id']}/tag", json={"person_id": person_id})
    calls = _count_embeds_and_reads(monkeypatch)
    # Zeros: what recognition._embed gives when no face is found.
    monkeypatch.setattr(recognition, "_embed", lambda image, box: _count(calls))
    monkeypatch.setattr(recognition, "_match_threshold", lambda kind: -1.0)

    assert _incremental_refresh_and_wait()["matched"] == 0
    reads = calls["read"]
    assert _incremental_refresh_and_wait()["matched"] == 0
    assert calls["read"] == reads


def _count(calls):
    calls["embed"] += 1
    return np.zeros(512)


def test_embed_returns_zeros_when_no_landmarks_are_found(monkeypatch):
    monkeypatch.setattr(recognition.face_embedding, "embed", lambda image, box: None)
    vector = recognition._embed(Image.new("RGB", (10, 10)), _BOX)
    assert vector.shape == (512,) and not vector.any()


def test_people_veto_only_the_same_box_and_pets_keep_every_rule():
    assert recognition._veto_rules("person") == {recognition.SAME_BOX}
    assert recognition._veto_rules("pet") == recognition.ALL_VETO_RULES
