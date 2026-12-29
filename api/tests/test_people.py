from PIL import Image

from conftest import sync_and_wait, write_image


def test_create_and_list_individuals(client):
    response = client.post("/api/individuals", json={"name": "Alice"})
    assert response.status_code == 201
    body = response.json()
    assert body["name"] == "Alice"
    assert body["has_representative_thumbnail"] is False
    assert isinstance(body["id"], str) and body["id"]

    listed = client.get("/api/individuals").json()["individuals"]
    assert [individual["name"] for individual in listed] == ["Alice"]


def test_create_individual_rejects_empty_name(client):
    response = client.post("/api/individuals", json={"name": "   "})
    assert response.status_code == 422


def test_create_individual_duplicate_name_conflicts(client):
    assert client.post("/api/individuals", json={"name": "Bob"}).status_code == 201
    response = client.post("/api/individuals", json={"name": "Bob"})
    assert response.status_code == 409


def test_individual_thumbnail_404_before_any_tag(client):
    person_id = client.post("/api/individuals", json={"name": "Carol"}).json()["id"]
    response = client.get(f"/api/individuals/{person_id}/thumbnail")
    assert response.status_code == 404


def _sync_one_detected_face(client, tmp_path, monkeypatch, box=None):
    from app import chat, face_detection

    box = box or {"x1": 1.0, "y1": 1.0, "x2": 5.0, "y2": 5.0}
    monkeypatch.setattr(chat, "caption_image", lambda image: "a person")
    monkeypatch.setattr(face_detection, "detect_faces", lambda image: [box])

    write_image(tmp_path / "photos" / "sample.jpg", size=(20, 20))
    sync_and_wait(client)

    photo_id = client.get("/api/photos").json()["photos"][0]["id"]
    face = client.get(f"/api/photos/{photo_id}/faces").json()["faces"][0]
    return photo_id, face


def test_tag_face_for_unknown_face_returns_404(client):
    person_id = client.post("/api/individuals", json={"name": "Dave"}).json()["id"]
    response = client.post("/api/faces/does-not-exist/tag", json={"person_id": person_id})
    assert response.status_code == 404


def test_tag_face_for_unknown_individual_returns_404(client, tmp_path, monkeypatch):
    _, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    response = client.post(f"/api/faces/{face['id']}/tag", json={"person_id": "does-not-exist"})
    assert response.status_code == 404


def test_tag_face_assigns_person_and_stores_representative_thumbnail(client, tmp_path, monkeypatch):
    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Erin"}).json()["id"]

    response = client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == face["id"]
    assert body["person_id"] == person_id
    assert body["tag_source"] == "manual"

    # The face row itself now carries the tag.
    faces = client.get(f"/api/photos/{photo_id}/faces").json()["faces"]
    assert faces[0]["person_id"] == person_id
    assert faces[0]["tag_source"] == "manual"

    # Tagging crops the face rectangle out of the original and stores it as
    # the individual's representative thumbnail.
    individuals = client.get("/api/individuals").json()["individuals"]
    tagged = next(i for i in individuals if i["id"] == person_id)
    assert tagged["has_representative_thumbnail"] is True

    thumbnail_response = client.get(f"/api/individuals/{person_id}/thumbnail")
    assert thumbnail_response.status_code == 200
    assert thumbnail_response.headers["content-type"] == "image/jpeg"
    assert len(thumbnail_response.content) > 0


def test_retagging_a_face_to_a_different_person_updates_both(client, tmp_path, monkeypatch):
    _, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    first_person = client.post("/api/individuals", json={"name": "Frank"}).json()["id"]
    second_person = client.post("/api/individuals", json={"name": "Grace"}).json()["id"]

    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": first_person})
    response = client.post(f"/api/faces/{face['id']}/tag", json={"person_id": second_person})
    assert response.status_code == 200
    assert response.json()["person_id"] == second_person
    assert response.json()["tag_source"] == "manual"


def test_tag_face_also_stores_a_per_face_thumbnail(client, tmp_path, monkeypatch):
    _, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Heidi"}).json()["id"]

    assert client.get(f"/api/faces/{face['id']}/thumbnail").status_code == 404

    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})

    response = client.get(f"/api/faces/{face['id']}/thumbnail")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert len(response.content) > 0


def _set_description(photo_id, text):
    from app.database import get_connection

    with get_connection() as conn:
        conn.execute("UPDATE photos SET description = %s WHERE id = %s", (text, photo_id))
        conn.commit()


def test_tag_face_leaves_the_description_to_the_worker(client, tmp_path, monkeypatch):
    from app import enrich

    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Quinn"}).json()["id"]
    _set_description(photo_id, "A day out.")

    calls = []
    monkeypatch.setattr(enrich, "enrich_description", lambda pid: calls.append(pid))

    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})

    assert calls == []
    assert client.get(f"/api/photos/{photo_id}").json()["description"] == "A day out."


def test_retagging_a_face_to_someone_else_clears_the_description(client, tmp_path, monkeypatch):
    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    first = client.post("/api/individuals", json={"name": "Quinn"}).json()["id"]
    second = client.post("/api/individuals", json={"name": "Rory"}).json()["id"]
    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": first})
    _set_description(photo_id, "Quinn at the beach.")

    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": second})

    assert client.get(f"/api/photos/{photo_id}").json()["description"] is None


def test_list_faces_for_individual(client, tmp_path, monkeypatch):
    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Ivan"}).json()["id"]

    assert client.get(f"/api/individuals/{person_id}/faces").json() == {"faces": []}

    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})

    response = client.get(f"/api/individuals/{person_id}/faces")
    assert response.status_code == 200
    assert response.json() == {
        "faces": [{"id": face["id"], "photo_id": photo_id, "tag_source": "manual", "match_confidence": None}]
    }


def test_list_faces_for_unknown_individual_returns_404(client):
    response = client.get("/api/individuals/does-not-exist/faces")
    assert response.status_code == 404


def test_untag_face_clears_person_id_and_thumbnail(client, tmp_path, monkeypatch):
    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Judy"}).json()["id"]
    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})

    response = client.delete(f"/api/faces/{face['id']}/tag")
    assert response.status_code == 204

    faces = client.get(f"/api/photos/{photo_id}/faces").json()["faces"]
    assert faces[0]["person_id"] is None
    assert faces[0]["tag_source"] is None
    assert client.get(f"/api/faces/{face['id']}/thumbnail").status_code == 404
    assert client.get(f"/api/individuals/{person_id}/faces").json() == {"faces": []}


def test_untag_face_clears_description_without_enriching(client, tmp_path, monkeypatch):
    from app import enrich
    from app.database import get_connection

    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Ray"}).json()["id"]
    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})
    with get_connection() as conn:
        conn.execute("UPDATE photos SET description = 'Ray at the beach.' WHERE id = %s", (photo_id,))
        conn.commit()

    calls = []
    monkeypatch.setattr(enrich, "enrich_description", lambda pid: calls.append(pid))

    client.delete(f"/api/faces/{face['id']}/tag")

    assert calls == []
    assert client.get(f"/api/photos/{photo_id}").json()["description"] is None


def test_untag_face_for_unknown_face_returns_404(client):
    response = client.delete("/api/faces/does-not-exist/tag")
    assert response.status_code == 404


def test_update_individual_renames(client):
    person_id = client.post("/api/individuals", json={"name": "Kevin"}).json()["id"]

    response = client.patch(f"/api/individuals/{person_id}", json={"name": "Ken"})
    assert response.status_code == 200
    assert response.json()["name"] == "Ken"

    listed = client.get("/api/individuals").json()["individuals"]
    assert [individual["name"] for individual in listed] == ["Ken"]


def test_update_individual_rejects_empty_name(client):
    person_id = client.post("/api/individuals", json={"name": "Laura"}).json()["id"]
    response = client.patch(f"/api/individuals/{person_id}", json={"name": "  "})
    assert response.status_code == 422


def test_update_individual_duplicate_name_conflicts(client):
    client.post("/api/individuals", json={"name": "Mallory"})
    person_id = client.post("/api/individuals", json={"name": "Nina"}).json()["id"]

    response = client.patch(f"/api/individuals/{person_id}", json={"name": "Mallory"})
    assert response.status_code == 409


def test_update_unknown_individual_returns_404(client):
    response = client.patch("/api/individuals/does-not-exist", json={"name": "Oscar"})
    assert response.status_code == 404


def test_delete_individual_untags_their_faces(client, tmp_path, monkeypatch):
    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Peggy"}).json()["id"]
    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})

    response = client.delete(f"/api/individuals/{person_id}")
    assert response.status_code == 204

    assert client.get("/api/individuals").json()["individuals"] == []
    faces = client.get(f"/api/photos/{photo_id}/faces").json()["faces"]
    assert faces[0]["person_id"] is None
    assert faces[0]["tag_source"] is None
    assert client.get(f"/api/faces/{face['id']}/thumbnail").status_code == 404


def test_delete_individual_clears_descriptions_without_enriching(client, tmp_path, monkeypatch):
    from app import enrich

    photo_id, face = _sync_one_detected_face(client, tmp_path, monkeypatch)
    person_id = client.post("/api/individuals", json={"name": "Sybil"}).json()["id"]
    client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})
    _set_description(photo_id, "Sybil at the beach.")

    calls = []
    monkeypatch.setattr(enrich, "enrich_description", lambda pid: calls.append(pid))

    client.delete(f"/api/individuals/{person_id}")

    assert calls == []
    assert client.get(f"/api/photos/{photo_id}").json()["description"] is None


def test_delete_unknown_individual_returns_404(client):
    response = client.delete("/api/individuals/does-not-exist")
    assert response.status_code == 404


def _names(client):
    return [i["name"] for i in client.get("/api/individuals").json()["individuals"]]


def test_group_crud_and_ordering(client):
    zed = client.post("/api/individual-groups", json={"name": "Zed"}).json()
    family = client.post("/api/individual-groups", json={"name": "Family", "sort_order": 2}).json()
    friends = client.post("/api/individual-groups", json={"name": "Friends", "sort_order": 1}).json()
    assert client.post("/api/individual-groups", json={"name": "Family"}).status_code == 409
    assert client.post("/api/individual-groups", json={"name": " "}).status_code == 422

    names = [g["name"] for g in client.get("/api/individual-groups").json()["groups"]]
    assert names == ["Friends", "Family", "Zed"]  # numbered first, unnumbered after

    renamed = client.patch(f"/api/individual-groups/{zed['id']}", json={"sort_order": 0}).json()
    assert renamed["name"] == "Zed" and renamed["sort_order"] == 0
    cleared = client.patch(f"/api/individual-groups/{zed['id']}", json={"sort_order": None}).json()
    assert cleared["sort_order"] is None
    assert client.patch("/api/individual-groups/nope", json={"name": "x"}).status_code == 404

    assert client.delete(f"/api/individual-groups/{friends['id']}").status_code == 204
    assert client.delete(f"/api/individual-groups/{friends['id']}").status_code == 404
    assert family["sort_order"] == 2


def test_assign_individuals_to_group_with_order(client):
    group = client.post("/api/individual-groups", json={"name": "Family"}).json()
    ids = {n: client.post("/api/individuals", json={"name": n}).json()["id"] for n in ("Cara", "Abe", "Bea")}

    assert _names(client) == ["Abe", "Bea", "Cara"]
    for name in ids:
        assert client.patch(f"/api/individuals/{ids[name]}", json={"group_id": group["id"]}).status_code == 200
    client.patch(f"/api/individuals/{ids['Cara']}", json={"sort_order": 1})
    client.patch(f"/api/individuals/{ids['Bea']}", json={"sort_order": 2})
    assert _names(client) == ["Cara", "Bea", "Abe"]

    # Partial PATCH leaves other fields alone; explicit null clears.
    renamed = client.patch(f"/api/individuals/{ids['Cara']}", json={"name": "Clara"}).json()
    assert renamed["group_id"] == group["id"] and renamed["sort_order"] == 1
    cleared = client.patch(f"/api/individuals/{ids['Cara']}", json={"sort_order": None}).json()
    assert cleared["sort_order"] is None and cleared["name"] == "Clara"
    assert _names(client) == ["Bea", "Abe", "Clara"]

    assert client.patch(f"/api/individuals/{ids['Abe']}", json={"group_id": "nope"}).status_code == 422
    assert client.patch(f"/api/individuals/{ids['Abe']}", json={"name": " "}).status_code == 422

    # Deleting the group ungroups, never deletes, its members.
    client.delete(f"/api/individual-groups/{group['id']}")
    listed = client.get("/api/individuals").json()["individuals"]
    assert len(listed) == 3 and all(i["group_id"] is None for i in listed)


def test_create_individual_in_group(client):
    group = client.post("/api/individual-groups", json={"name": "Pets"}).json()
    created = client.post(
        "/api/individuals", json={"name": "Rex", "kind": "pet", "group_id": group["id"], "sort_order": 3}
    ).json()
    assert created["group_id"] == group["id"] and created["sort_order"] == 3
    assert client.post("/api/individuals", json={"name": "X", "group_id": "nope"}).status_code == 422


def _two_tagged_faces(client, tmp_path, monkeypatch):
    """One person tagged on two differently coloured faces; the second is
    tagged last, so it is the preview."""
    from app import chat, face_detection

    boxes = [{"x1": 0.0, "y1": 0.0, "x2": 10.0, "y2": 20.0}, {"x1": 10.0, "y1": 0.0, "x2": 20.0, "y2": 20.0}]
    monkeypatch.setattr(chat, "caption_image", lambda image: "two people")
    monkeypatch.setattr(face_detection, "detect_faces", lambda image: boxes)
    path = tmp_path / "photos" / "pair.jpg"
    write_image(path, size=(20, 20))
    with Image.open(path) as image:
        image.paste("blue", (10, 0, 20, 20))
        image.save(path)
    sync_and_wait(client)

    photo_id = client.get("/api/photos").json()["photos"][0]["id"]
    faces = sorted(client.get(f"/api/photos/{photo_id}/faces").json()["faces"], key=lambda f: f["x1"])
    person_id = client.post("/api/individuals", json={"name": "Rae"}).json()["id"]
    for face in faces:
        client.post(f"/api/faces/{face['id']}/tag", json={"person_id": person_id})
    return photo_id, person_id, faces


def _preview(client, person_id):
    return client.get(f"/api/individuals/{person_id}/thumbnail")


def _crop(client, face):
    return client.get(f"/api/faces/{face['id']}/thumbnail").content


def test_untagging_the_preview_face_falls_back_to_another_then_clears(client, tmp_path, monkeypatch):
    _, person_id, (first, second) = _two_tagged_faces(client, tmp_path, monkeypatch)
    first_crop = _crop(client, first)
    assert _preview(client, person_id).content == _crop(client, second)

    client.delete(f"/api/faces/{second['id']}/tag")
    assert _preview(client, person_id).content == first_crop

    client.delete(f"/api/faces/{first['id']}/tag")
    assert _preview(client, person_id).status_code == 404


def test_untagging_another_face_keeps_the_preview(client, tmp_path, monkeypatch):
    _, person_id, (first, second) = _two_tagged_faces(client, tmp_path, monkeypatch)
    preview = _preview(client, person_id).content

    client.delete(f"/api/faces/{first['id']}/tag")
    assert _preview(client, person_id).content == preview


def test_moving_the_preview_face_updates_the_old_person(client, tmp_path, monkeypatch):
    _, person_id, (first, second) = _two_tagged_faces(client, tmp_path, monkeypatch)
    first_crop = _crop(client, first)
    other_id = client.post("/api/individuals", json={"name": "Sol"}).json()["id"]

    client.post(f"/api/faces/{second['id']}/tag", json={"person_id": other_id})
    assert _preview(client, person_id).content == first_crop


def test_deleting_the_photo_clears_the_preview(client, tmp_path, monkeypatch):
    photo_id, person_id, _ = _two_tagged_faces(client, tmp_path, monkeypatch)

    assert client.delete(f"/api/photos/{photo_id}").status_code == 204
    assert _preview(client, person_id).status_code == 404


def test_sync_removing_the_photo_clears_the_preview(client, tmp_path, monkeypatch):
    _, person_id, _ = _two_tagged_faces(client, tmp_path, monkeypatch)
    write_image(tmp_path / "photos" / "other.jpg")
    (tmp_path / "photos" / "pair.jpg").unlink()

    sync_and_wait(client)
    assert _preview(client, person_id).status_code == 404


def test_redetecting_faces_clears_the_preview(client, tmp_path, monkeypatch):
    from app import storage

    photo_id, person_id, _ = _two_tagged_faces(client, tmp_path, monkeypatch)

    storage.replace_faces(photo_id, [])
    assert _preview(client, person_id).status_code == 404


def test_backfill_repairs_a_preview_left_stale(client, tmp_path, monkeypatch):
    from app import database

    _, person_id, (first, second) = _two_tagged_faces(client, tmp_path, monkeypatch)
    first_crop = _crop(client, first)
    # The state an earlier version left behind: untagged, preview untouched.
    with database.get_connection() as conn:
        conn.execute("UPDATE faces SET person_id = NULL, thumbnail = NULL WHERE id = %s", (second["id"],))
        conn.commit()

    database.backfill_data()
    assert _preview(client, person_id).content == first_crop
