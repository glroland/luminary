"""POST /api/faces/confirm: turning auto tags into manual ones without ever
writing to a manual tag."""

import uuid

import pytest

from app.database import get_connection
from test_recognition import _incremental_refresh_and_wait, _solid_jpeg_bytes, _sync_two_photos

EDITOR_PW = "plain-editor-pass"
BOX = {"x1": 1.0, "y1": 1.0, "x2": 5.0, "y2": 5.0}
ELSEWHERE = {"x1": 50.0, "y1": 50.0, "x2": 60.0, "y2": 60.0}


def _person(client, name):
    return client.post("/api/individuals", json={"name": name}).json()["id"]


def _face(person_id, tag_source="auto", photo_id=None, thumbnail=b"crop"):
    """A tagged face row (auto ones carry a score), with its photo."""
    face_id = str(uuid.uuid4())
    photo_id = photo_id or str(uuid.uuid4())
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes) "
            "VALUES (%s, %s, 'image/jpeg', 1) ON CONFLICT (id) DO NOTHING",
            (photo_id, f"{photo_id}.jpg"),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id, tag_source, match_confidence, thumbnail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (face_id, photo_id, *BOX.values(), person_id, tag_source,
             0.6 if tag_source == "auto" else None, thumbnail),
        )
        conn.commit()
    return face_id


def _rejection(person_id, photo_id, box=BOX):
    rejection_id = str(uuid.uuid4())
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO face_rejections (id, person_id, photo_id, x1, y1, x2, y2, thumbnail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (rejection_id, person_id, photo_id, *box.values(), b"crop"),
        )
        conn.commit()
    return rejection_id


def _row(face_id):
    # xmin changes on any write, even one that stores the same values.
    with get_connection() as conn:
        return dict(conn.execute("SELECT xmin::text AS version, * FROM faces WHERE id = %s", (face_id,)).fetchone())


def _rejection_ids():
    with get_connection() as conn:
        return {row["id"] for row in conn.execute("SELECT id FROM face_rejections").fetchall()}


def _confirm(client, person_id, face_ids):
    return client.post("/api/faces/confirm", json={"person_id": person_id, "face_ids": face_ids})


def test_confirming_makes_an_auto_tag_manual(client):
    alice = _person(client, "Alice")
    face_id = _face(alice)
    before = _row(face_id)

    response = _confirm(client, alice, [face_id])

    assert response.status_code == 200
    assert response.json() == {"face_ids": [face_id]}
    after = _row(face_id)
    assert (after["tag_source"], after["match_confidence"]) == ("manual", None)
    assert (after["person_id"], after["thumbnail"]) == (alice, before["thumbnail"])


@pytest.mark.parametrize("confirm_as_own_person", [True, False])
def test_a_manual_face_and_its_rejections_are_never_written(client, confirm_as_own_person):
    alice, bob = _person(client, "Alice"), _person(client, "Bob")
    face_id = _face(alice, "manual")
    photo_id = _row(face_id)["photo_id"]
    rejections = {_rejection(alice, photo_id), _rejection(bob, photo_id)}
    before = _row(face_id)

    response = _confirm(client, alice if confirm_as_own_person else bob, [face_id])

    assert response.json() == {"face_ids": []}
    assert _row(face_id) == before
    assert _rejection_ids() == rejections


def test_a_mixed_batch_confirms_only_that_persons_auto_faces(client):
    alice, bob = _person(client, "Alice"), _person(client, "Bob")
    good = [_face(alice), _face(alice)]
    others = [_face(alice, "manual"), _face(bob), _face(None, None)]
    before = [_row(face_id) for face_id in others]

    response = _confirm(client, alice, [*others, "unknown", *good, good[0]])

    assert response.status_code == 200
    assert sorted(response.json()["face_ids"]) == sorted(good)
    assert [_row(face_id) for face_id in others] == before


def test_a_stale_id_is_skipped(client):
    alice, bob = _person(client, "Alice"), _person(client, "Bob")
    face_id = _face(alice)
    # Re-tagged by hand after the page listed it.
    client.post(f"/api/faces/{face_id}/tag", json={"person_id": bob})
    before = _row(face_id)

    assert _confirm(client, alice, [face_id]).json() == {"face_ids": []}
    assert _row(face_id) == before


def test_empty_and_unknown_requests_confirm_nothing(client):
    assert _confirm(client, "nobody", ["unknown"]).json() == {"face_ids": []}
    assert _confirm(client, "nobody", []).json() == {"face_ids": []}


def test_confirming_removes_only_that_persons_overlapping_rejections(client):
    alice, bob = _person(client, "Alice"), _person(client, "Bob")
    face_id = _face(alice)
    photo_id = _row(face_id)["photo_id"]
    _rejection(alice, photo_id)
    kept = {
        _rejection(alice, photo_id, ELSEWHERE),
        _rejection(bob, photo_id),
        _rejection(alice, "another-photo"),
    }

    _confirm(client, alice, [face_id])

    assert _rejection_ids() == kept


def test_a_confirmed_face_is_a_matching_reference_like_a_manual_one(client, tmp_path, monkeypatch):
    photos, face_a, face_b = _sync_two_photos(client, tmp_path, monkeypatch, "red", "red")
    alice = _person(client, "Alice")
    with get_connection() as conn:
        conn.execute(
            "UPDATE faces SET person_id = %s, tag_source = 'auto', match_confidence = 0.6, thumbnail = %s "
            "WHERE id = %s",
            (alice, _solid_jpeg_bytes("red"), face_a["id"]),
        )
        conn.commit()
    # An auto tag is no reference, so there is nothing to match against.
    assert _incremental_refresh_and_wait()["matched"] == 0

    _confirm(client, alice, [face_a["id"]])

    assert _incremental_refresh_and_wait()["matched"] == 1
    matched = _row(face_b["id"])
    assert (matched["person_id"], matched["tag_source"]) == (alice, "auto")


@pytest.mark.parametrize("password, status", [(None, 403), (EDITOR_PW, 200), ("admin", 200)])
def test_only_editors_and_admins_may_confirm(client, monkeypatch, password, status):
    alice = _person(client, "Alice")
    face_id = _face(alice)
    admin_password = "plain-admin-pass"
    monkeypatch.setenv("LUMINARY_AUTH_ENABLED", "1")
    monkeypatch.setenv("LUMINARY_GUEST_MODE_ENABLED", "1")
    monkeypatch.setenv("LUMINARY_ADMIN_PASSWORD", admin_password)
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", EDITOR_PW)
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "s" * 40)
    if password:
        secret = admin_password if password == "admin" else password
        assert client.post("/api/auth/login", json={"password": secret}).status_code == 200

    assert _confirm(client, alice, [face_id]).status_code == status
    assert _row(face_id)["tag_source"] == ("manual" if status == 200 else "auto")
