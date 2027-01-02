"""A worker run with nothing new does no model work; --rescan redoes it."""

from app import embeddings, enrich, geocode, pet_embedding, pets, recognition, worker
from app.database import get_connection
from conftest import refresh_descriptions_and_wait, refresh_locations_and_wait, refresh_pets_and_wait


def _insert_photo(photo_id, **columns):
    row = {"id": photo_id, "filename": f"{photo_id}.jpg", "content_type": "image/jpeg", "size_bytes": 1, **columns}
    with get_connection() as conn:
        conn.execute(
            f"INSERT INTO photos ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values())
        )
        conn.commit()


def _fake_llm(monkeypatch):
    calls = []
    monkeypatch.setattr(enrich, "_compose", lambda photo_id, facts: calls.append(photo_id) or f"About {photo_id}.")
    # Stands in for the real embedding model: one row per description.
    def embed(photo_id):
        with get_connection() as conn:
            conn.execute("DELETE FROM photo_embeddings WHERE photo_id = %s", (photo_id,))
            conn.execute(
                "INSERT INTO photo_embeddings (id, photo_id, source_type, sentence_index, sentence_text) "
                "VALUES (%s, %s, 'D', 0, 'x')",
                (f"e-{photo_id}", photo_id),
            )
            conn.commit()
        return True

    monkeypatch.setattr(embeddings, "embed_description", embed)
    return calls


def test_a_second_description_run_calls_the_llm_for_nothing(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("a")
    _insert_photo("b")

    assert refresh_descriptions_and_wait()["total"] == 2
    assert sorted(calls) == ["a", "b"]

    status = refresh_descriptions_and_wait()
    assert (status["total"], status["updated"], len(calls)) == (0, 0, 2)


def test_only_the_photo_whose_facts_changed_is_rewritten(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("a")
    _insert_photo("b")
    refresh_descriptions_and_wait()
    calls.clear()

    with get_connection() as conn:
        conn.execute("UPDATE photos SET location_name = 'Boone' WHERE id = 'b'")
        conn.commit()

    assert refresh_descriptions_and_wait()["total"] == 1
    assert calls == ["b"]


def test_tagging_someone_rewrites_that_photo(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("a")
    refresh_descriptions_and_wait()
    calls.clear()
    with get_connection() as conn:
        conn.execute("INSERT INTO individuals (id, name, created_at) VALUES ('p', 'Alice', '2024')")
        conn.execute("INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id) VALUES ('f', 'a', 0, 0, 1, 1, 'p')")
        conn.commit()

    refresh_descriptions_and_wait()
    assert calls == ["a"]


def test_rescan_rewrites_everything(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("a")
    refresh_descriptions_and_wait()

    assert refresh_descriptions_and_wait(rescan=True)["updated"] == 1
    assert calls == ["a", "a"]


def test_descriptions_from_before_the_upgrade_are_not_rewritten(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("old", description="Written last week.")

    refresh_descriptions_and_wait()
    assert calls == []


def test_a_missing_embedding_is_made_without_calling_the_llm(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    _insert_photo("a")
    refresh_descriptions_and_wait()
    with get_connection() as conn:
        conn.execute("DELETE FROM photo_embeddings")
        conn.commit()

    assert refresh_descriptions_and_wait()["updated"] == 1
    assert calls == ["a"]


def test_a_failed_llm_call_is_retried_next_run(client, monkeypatch):
    _insert_photo("a")

    def boom(photo_id, facts):
        raise RuntimeError("LLM down")

    monkeypatch.setattr(enrich, "_compose", boom)
    assert refresh_descriptions_and_wait()["updated"] == 0

    calls = _fake_llm(monkeypatch)
    refresh_descriptions_and_wait()
    assert calls == ["a"]


def test_locations_looks_up_only_photos_without_one(client, monkeypatch):
    calls = _fake_llm(monkeypatch)
    lookups = []
    monkeypatch.setattr(geocode, "reverse_geocode", lambda lat, lon, **kw: lookups.append(lat))
    _insert_photo("done", latitude=1.0, longitude=1.0, location_name="Boone")
    _insert_photo("ocean", latitude=2.0, longitude=2.0)

    refresh_locations_and_wait()
    assert lookups == [2.0]
    # No address there: remembered, so not looked up again.
    assert refresh_locations_and_wait()["total"] == 0
    assert lookups == [2.0]
    assert calls == ["ocean"]  # it had no description yet

    assert refresh_locations_and_wait(rescan=True)["total"] == 2
    assert calls == ["ocean", "done"]  # "ocean" is unchanged, so not rewritten


def test_notes_already_embedded_are_skipped_unless_rescanning(client, monkeypatch):
    with get_connection() as conn:
        for note_id in ("n1", "n2"):
            conn.execute(
                "INSERT INTO photo_notes (id, photo_id, author_subject, author_name, body) "
                "VALUES (%s, 'a', 's', 'S', 'Hi.')",
                (note_id,),
            )
        conn.execute(
            "INSERT INTO photo_embeddings (id, photo_id, source_type, source_id, sentence_index, sentence_text) "
            "VALUES ('e', 'a', 'N', 'n1', 0, 'Hi.')"
        )
        conn.commit()
    embedded = []
    monkeypatch.setattr(embeddings, "embed_note", lambda note_id: embedded.append(note_id) or True)

    embeddings.embed_all_notes()
    assert embedded == ["n2"]
    embedded.clear()
    embeddings.embed_all_notes(rescan=True)
    assert sorted(embedded) == ["n1", "n2"]


def test_pets_with_nothing_to_scan_loads_no_model(client, monkeypatch):
    monkeypatch.setenv("LUMINARY_PET_DETECTION", "1")
    loaded = []
    monkeypatch.setattr(pets.pet_detection, "ensure_configured", lambda: loaded.append(True))

    assert refresh_pets_and_wait()["status"] == "completed"
    assert loaded == []


def test_a_rejected_face_is_embedded_only_once(client, monkeypatch):
    with get_connection() as conn:
        conn.execute("INSERT INTO individuals (id, name, created_at, kind) VALUES ('p', 'Rex', '2024', 'pet')")
        conn.execute(
            "INSERT INTO face_rejections (id, person_id, photo_id, x1, y1, x2, y2, thumbnail) "
            "VALUES ('r', 'p', 'a', 0, 0, 1, 1, %s)",
            (_jpeg(),),
        )
        conn.commit()
    embeds = []
    monkeypatch.setattr(pet_embedding, "embed", lambda image: embeds.append(1) or [1.0, 0.0])

    first = recognition._rejection_embeddings("pet")["p"][0]["embedding"]
    second = recognition._rejection_embeddings("pet")["p"][0]["embedding"]
    assert len(embeds) == 1
    assert list(first) == list(second) == [1.0, 0.0]


def _jpeg():
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8)).save(buffer, "JPEG")
    return buffer.getvalue()


def test_progress_line_estimates_the_time_left():
    snapshot = {"status": "running", "processed": 10, "total": 130}
    assert worker._progress_line("descriptions", snapshot, 60).endswith("-- about 12m left")
    assert "left" not in worker._progress_line("sync", snapshot, 60)
