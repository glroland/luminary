import logging

import pytest
from conftest import sync_and_wait, write_image


def test_list_get_and_delete_photo(client, tmp_path):
    response = client.get("/api/photos")
    assert response.status_code == 200
    assert response.json() == {"photos": []}

    write_image(tmp_path / "photos" / "sample.jpg")
    status = sync_and_wait(client)
    assert status["status"] == "completed"
    assert status["inserted"] == 1

    photo = client.get("/api/photos").json()["photos"][0]
    assert photo["filename"] == "sample.jpg"
    assert photo["width"] == 10
    assert photo["height"] == 10
    assert photo["created_at"]

    get_response = client.get(f"/api/photos/{photo['id']}")
    assert get_response.status_code == 200

    thumbnail_response = client.get(f"/api/photos/{photo['id']}/thumbnail")
    assert thumbnail_response.status_code == 200
    assert thumbnail_response.headers["content-type"] == "image/jpeg"
    assert len(thumbnail_response.content) > 0

    original_response = client.get(f"/api/photos/{photo['id']}/original")
    assert original_response.status_code == 200

    delete_response = client.delete(f"/api/photos/{photo['id']}")
    assert delete_response.status_code == 204

    assert client.get("/api/photos").json() == {"photos": []}


def test_duplicate_photos_csv_lists_each_duplicate_against_the_earliest_original(client, tmp_path):
    photos_dir = tmp_path / "photos"
    write_image(photos_dir / "first.jpg", size=(10, 10), color="red")
    sync_and_wait(client)  # indexes first.jpg with an earlier created_at than the second sync below

    write_image(photos_dir / "second.jpg", size=(10, 10), color="red")  # byte-identical to first.jpg
    write_image(photos_dir / "unique.jpg", size=(20, 20), color="blue")
    sync_and_wait(client)

    response = client.get("/api/photos/duplicates/csv?mode=exact")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="duplicate_photos.csv"'

    rows = response.text.strip().splitlines()
    assert rows[0] == '"Duplicate Image","Original Image"'
    assert rows[1:] == ['"second.jpg","first.jpg"']  # unique.jpg has no duplicate, so no row for it


def test_duplicate_photos_csv_has_only_a_header_when_there_are_no_duplicates(client, tmp_path):
    write_image(tmp_path / "photos" / "only.jpg")
    sync_and_wait(client)

    response = client.get("/api/photos/duplicates/csv?mode=exact")

    assert response.status_code == 200
    assert response.text.strip().splitlines() == ['"Duplicate Image","Original Image"']


def test_delete_removes_index_entry_but_not_the_source_file(client, tmp_path):
    image_path = tmp_path / "photos" / "sample.jpg"
    write_image(image_path)
    sync_and_wait(client)
    photo = client.get("/api/photos").json()["photos"][0]

    client.delete(f"/api/photos/{photo['id']}")

    # The underlying file on the photos backend must be untouched.
    assert image_path.exists()

    # Since the file is still there, a re-sync indexes it again.
    status = sync_and_wait(client)
    assert status["inserted"] == 1
    assert len(client.get("/api/photos").json()["photos"]) == 1


def test_purge_clears_photos_faces_and_individuals_but_not_the_source_file(client, tmp_path):
    image_path = tmp_path / "photos" / "sample.jpg"
    write_image(image_path)
    sync_and_wait(client)
    assert len(client.get("/api/photos").json()["photos"]) == 1

    person_id = client.post("/api/individuals", json={"name": "Alice"}).json()["id"]

    response = client.delete("/api/purge")
    assert response.status_code == 204

    assert client.get("/api/photos").json() == {"photos": []}
    assert client.get("/api/individuals").json() == {"individuals": []}
    assert client.get(f"/api/individuals/{person_id}/faces").status_code == 404

    # The underlying file on the photos backend must be untouched.
    assert image_path.exists()

    # Since the file is still there, a re-sync indexes it again.
    status = sync_and_wait(client)
    assert status["inserted"] == 1
    assert len(client.get("/api/photos").json()["photos"]) == 1


def test_upload_endpoint_is_disabled(client, caplog):
    with caplog.at_level(logging.WARNING, logger="app.routers.photos"):
        response = client.post(
            "/api/photos", files={"file": ("sample.jpg", b"not-a-real-image", "image/jpeg")}
        )
    assert response.status_code == 403
    assert any("disabled" in record.message.lower() for record in caplog.records)


def test_get_missing_photo_returns_404(client):
    response = client.get("/api/photos/does-not-exist")
    assert response.status_code == 404


def test_delete_missing_photo_returns_404(client):
    response = client.delete("/api/photos/does-not-exist")
    assert response.status_code == 404


def test_get_faces_returns_stored_boxes(client, tmp_path, monkeypatch):
    from app import chat, face_detection

    monkeypatch.setattr(chat, "caption_image", lambda image: "two people")
    monkeypatch.setattr(face_detection, "detect_faces", lambda image: [{"x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0}])

    write_image(tmp_path / "photos" / "sample.jpg")
    sync_and_wait(client)
    photo_id = client.get("/api/photos").json()["photos"][0]["id"]

    response = client.get(f"/api/photos/{photo_id}/faces")
    assert response.status_code == 200
    faces = response.json()["faces"]
    assert len(faces) == 1
    face = faces[0]
    assert isinstance(face["id"], str) and face["id"]
    assert face["person_id"] is None
    assert {k: face[k] for k in ("x1", "y1", "x2", "y2")} == {"x1": 1.0, "y1": 2.0, "x2": 3.0, "y2": 4.0}


def test_get_faces_returns_empty_list_when_no_faces_were_detected(client, tmp_path):
    write_image(tmp_path / "photos" / "sample.jpg")
    sync_and_wait(client)  # florence unconfigured by default -- no faces ever ran
    photo_id = client.get("/api/photos").json()["photos"][0]["id"]

    response = client.get(f"/api/photos/{photo_id}/faces")
    assert response.status_code == 200
    assert response.json() == {"faces": []}


def test_get_faces_for_missing_photo_returns_404(client):
    response = client.get("/api/photos/does-not-exist/faces")
    assert response.status_code == 404


def test_search_photos_rejects_an_empty_query(client):
    response = client.get("/api/photos/search", params={"q": "   "})
    assert response.status_code == 400


def test_search_photos_returns_503_when_not_configured(client, monkeypatch):
    from app import embeddings, storage

    # Not an API-key check anymore (embeddings.py embeds with a local
    # model now, not an OpenAI-compatible endpoint) -- simulate the local
    # model failing to load instead, same as test_embeddings.py's own
    # "not configured" test.
    def boom(text, is_query=False):
        raise embeddings.EmbeddingNotConfigured("simulated missing dependency")

    monkeypatch.setattr(storage.embeddings, "embed_text", boom)

    response = client.get("/api/photos/search", params={"q": "a cat"})

    assert response.status_code == 503


def test_search_photos_returns_results_ordered_by_similarity(client, monkeypatch):
    from app import embeddings, storage
    from app.database import get_connection
    from pgvector import Vector

    def dims(*leading):
        return list(leading) + [0.0] * (embeddings.EMBEDDING_DIMENSIONS - len(leading))

    with get_connection() as conn:
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at, description) "
            "VALUES (%s, %s, 'image/jpeg', 1, '2024-01-01T00:00:00', %s)",
            ("photo-identical", "a.jpg", "a cat on a sofa"),
        )
        conn.execute(
            "INSERT INTO photo_embeddings (id, photo_id, source_type, sentence_index, sentence_text, embedding) "
            "VALUES (%s, %s, 'D', 0, %s, %s)",
            ("photo-identical-s0", "photo-identical", "a cat on a sofa", Vector(dims(1.0, 0.0))),
        )
        conn.execute(
            "INSERT INTO photos (id, filename, content_type, size_bytes, created_at, description) "
            "VALUES (%s, %s, 'image/jpeg', 1, '2024-01-01T00:00:00', %s)",
            ("photo-orthogonal", "b.jpg", "a mountain at dusk"),
        )
        conn.execute(
            "INSERT INTO photo_embeddings (id, photo_id, source_type, sentence_index, sentence_text, embedding) "
            "VALUES (%s, %s, 'D', 0, %s, %s)",
            ("photo-orthogonal-s0", "photo-orthogonal", "a mountain at dusk", Vector(dims(0.0, 1.0))),
        )
        conn.commit()
    monkeypatch.setattr(storage.embeddings, "embed_text", lambda text, is_query=False: Vector(dims(1.0, 0.0)))

    response = client.get("/api/photos/search", params={"q": "a cat", "threshold": 0.5})

    assert response.status_code == 200
    results = response.json()["results"]
    assert [r["id"] for r in results] == ["photo-identical"]
    assert results[0]["similarity"] == pytest.approx(1.0, abs=1e-3)


def test_duplicate_photos_csv_similar_mode_has_extended_columns(client, tmp_path):
    from PIL import Image, ImageDraw

    def scene(size):
        img = Image.new("RGB", size, (30, 60, 120))
        d = ImageDraw.Draw(img)
        w, h = size
        d.rectangle([w * 0.1, h * 0.1, w * 0.5, h * 0.6], fill=(220, 200, 40))
        d.ellipse([w * 0.5, h * 0.4, w * 0.9, h * 0.9], fill=(200, 30, 30))
        return img

    photos_dir = tmp_path / "photos"
    photos_dir.mkdir(exist_ok=True)
    scene((800, 600)).save(photos_dir / "big.jpg", "JPEG")
    scene((200, 150)).save(photos_dir / "small.png", "PNG")
    sync_and_wait(client)

    response = client.get("/api/photos/duplicates/csv?mode=similar")

    assert response.status_code == 200
    rows = response.text.strip().splitlines()
    assert rows[0] == (
        '"Duplicate Image","Original Image","Match Type","Distance","Duplicate Size","Original Size"'
    )
    assert len(rows) == 2
    assert rows[1].startswith('"small.png","big.jpg","resize",')
    assert rows[1].endswith('"200x150","800x600"')


def test_duplicate_photos_csv_rejects_unknown_mode(client):
    assert client.get("/api/photos/duplicates/csv?mode=bogus").status_code == 422


def test_list_leaves_descriptions_out_and_revalidates_with_an_etag(client, tmp_path):
    write_image(tmp_path / "photos" / "a.jpg")
    sync_and_wait(client)

    first = client.get("/api/photos")
    photo = first.json()["photos"][0]
    assert "description" not in photo and "vlm_description" not in photo
    assert "description" in client.get(f"/api/photos/{photo['id']}").json()
    assert first.headers["cache-control"] == "private, no-cache"

    etag = first.headers["etag"]
    # A compressing proxy hands the tag back weakened.
    for tag in (etag, f"W/{etag}"):
        repeat = client.get("/api/photos", headers={"If-None-Match": tag})
        assert repeat.status_code == 304 and not repeat.content

    write_image(tmp_path / "photos" / "b.jpg")
    sync_and_wait(client)
    changed = client.get("/api/photos", headers={"If-None-Match": etag})
    assert changed.status_code == 200 and len(changed.json()["photos"]) == 2
