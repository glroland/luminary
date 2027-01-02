import pytest

from app import enrich, face_recheck, people, recognition, worker
from app.database import get_connection
from conftest import _run_and_wait, write_image

RED = (255, 0, 0)
BLUE = (0, 0, 255)

# A crash on the job thread must fail the test, not just warn.
pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")


def _embed(image, box=None):
    r, g, b = image.convert("RGB").resize((1, 1)).getpixel((0, 0))
    return [float(r), float(g), float(b)]


def _jpeg(color):
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color=color).save(buffer, "JPEG")
    return buffer.getvalue()


def _add_face(photos, name, color, person_id, source):
    write_image(photos / f"{name}.jpg", size=(20, 20), color=color)
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, description) "
            "VALUES (%s, %s, 'image/jpeg', 1, 'old')",
            (name, f"{name}.jpg"),
        )
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id, tag_source, thumbnail, match_confidence) "
            "VALUES (%s, %s, 0, 0, 1, 1, %s, %s, %s, %s)",
            (name, name, person_id, source, _jpeg(color), 0.9 if source == "auto" else None),
        )
        conn.commit()


def _tags():
    with get_connection() as conn:
        rows = conn.execute("SELECT id, person_id, tag_source FROM faces").fetchall()
    return {row["id"]: (row["person_id"], row["tag_source"]) for row in rows}


def _setup(client, photos, monkeypatch):
    monkeypatch.setattr(recognition, "_embed", _embed)
    monkeypatch.setattr(enrich, "enrich_description", lambda photo_id: None)
    red, blue, unreferenced = (
        client.post("/api/individuals", json={"name": name}).json()["id"] for name in ("Red", "Blue", "Nobody")
    )
    _add_face(photos, "ref-red", RED, red, "manual")
    _add_face(photos, "ref-blue", BLUE, blue, "manual")
    _add_face(photos, "right", RED, red, "auto")
    _add_face(photos, "wrong", BLUE, red, "auto")
    _add_face(photos, "stranger", (0, 255, 0), red, "auto")
    _add_face(photos, "unjudged", RED, unreferenced, "auto")
    _add_face(photos, "manual", BLUE, red, "manual")
    return red, blue, unreferenced


def _wait(start, module, what):
    status = _run_and_wait(start, module, what)
    module._thread.join(timeout=10)
    return status


def _descriptions():
    with get_connection() as conn:
        return {r["id"]: r["description"] for r in conn.execute("SELECT id, description FROM photos").fetchall()}


def test_report_only_changes_nothing(client, tmp_path, monkeypatch, caplog):
    red, blue, _ = _setup(client, tmp_path / "photos", monkeypatch)
    # "manual" (a blue face tagged Red by hand) would pull Red's reference off.
    with get_connection() as conn:
        conn.execute("DELETE FROM faces WHERE id = 'manual'")
        conn.commit()
    before = _tags()

    with caplog.at_level("INFO", logger="app.face_recheck"):
        status = _wait(face_recheck.start, face_recheck, "recheck")

    assert status["status"] == "completed"
    assert (status["kept"], status["moved"], status["removed"], status["skipped"]) == (1, 1, 1, 1)
    assert _tags() == before
    assert set(_descriptions().values()) == {"old"}
    assert "would move a face in wrong.jpg" in caplog.text
    assert "would remove Red" in caplog.text


def test_the_faces_run_leaves_existing_tags_alone(client, tmp_path, monkeypatch):
    _setup(client, tmp_path / "photos", monkeypatch)
    before = _tags()

    status = _wait(recognition.start_refresh, recognition, "faces")

    assert status["status"] == "completed"
    assert _tags() == before
    assert set(_descriptions().values()) == {"old"}


def test_recheck_is_not_in_the_default_chain():
    assert "recheck" not in worker.DEFAULT_CHAIN


@pytest.mark.parametrize("starting, rejected", [("auto", True), ("manual", False)])
def test_retagging_an_auto_tag_rejects_the_old_individual(client, tmp_path, monkeypatch, starting, rejected):
    monkeypatch.setattr(enrich, "enrich_description", lambda photo_id: None)
    red, blue = (client.post("/api/individuals", json={"name": n}).json()["id"] for n in ("Red", "Blue"))
    _add_face(tmp_path / "photos", "face", RED, red, starting)

    people.tag_face("face", blue, defer_slow_work=True)

    with get_connection() as conn:
        rows = conn.execute("SELECT person_id FROM face_rejections").fetchall()
    assert [row["person_id"] for row in rows] == ([red] if rejected else [])


def test_confirming_an_auto_tag_rejects_nobody(client, tmp_path, monkeypatch):
    red = client.post("/api/individuals", json={"name": "Red"}).json()["id"]
    _add_face(tmp_path / "photos", "face", RED, red, "auto")

    people.tag_face("face", red, defer_slow_work=True)

    with get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM face_rejections").fetchone()["n"] == 0
    assert _tags()["face"] == (red, "manual")
