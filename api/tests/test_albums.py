"""albums.py: dynamic membership, through the HTTP API."""

import uuid
from datetime import datetime

from app import tags
from app.database import get_connection


def add_photo(when=None, **columns):
    photo_id = str(uuid.uuid4())
    values = {
        "id": photo_id,
        "filename": f"{photo_id}.jpg",
        "content_type": "image/jpeg",
        "size_bytes": 1,
        "created_at": when.isoformat() if when else None,
        "thumbnail": b"x",
    }
    values.update(columns)
    with get_connection() as conn:
        conn.execute(
            f"INSERT INTO photos ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))})",
            tuple(values.values()),
        )
        conn.commit()
    return photo_id


def add_face(photo_id, person_id):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO faces (id, photo_id, x1, y1, x2, y2, person_id) VALUES (%s, %s, 0, 0, 1, 1, %s)",
            (str(uuid.uuid4()), photo_id, person_id),
        )
        conn.commit()


def make_album(client, **body):
    body.setdefault("name", "Album")
    response = client.post("/api/albums", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def ids(client, album):
    return client.get(f"/api/albums/{album['id']}/photos").json()["photo_ids"]


def test_create_list_rename_delete(client):
    album = make_album(client, name="Summer")
    assert album["photo_count"] == 0
    assert [a["name"] for a in client.get("/api/albums").json()["albums"]] == ["Summer"]
    assert client.post("/api/albums", json={"name": "Summer"}).status_code == 409
    assert client.post("/api/albums", json={"name": "  "}).status_code == 422
    renamed = client.patch(f"/api/albums/{album['id']}", json={"name": "Winter"})
    assert renamed.json()["name"] == "Winter"
    assert client.delete(f"/api/albums/{album['id']}").status_code == 204
    assert client.get(f"/api/albums/{album['id']}").status_code == 404


def test_empty_album_has_no_photos(client):
    add_photo(datetime(2020, 1, 1))
    assert ids(client, make_album(client)) == []


def test_manual_add_and_remove(client):
    a, b = add_photo(), add_photo()
    album = make_album(client)
    updated = client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [a, a, "nope"]}).json()
    assert updated["manual_photo_count"] == 1
    assert ids(client, album) == [a]
    client.post(f"/api/albums/{album['id']}/photos/remove", json={"photo_ids": [a, b]})
    assert ids(client, album) == []


def test_manual_photo_ids_lists_only_hand_picks_and_ignores_the_date_range(client):
    by_hand = add_photo(datetime(2020, 1, 1))
    by_tag = add_photo(datetime(2024, 6, 1))
    tag = tags.create_tag("t")
    tags.tag_photo(by_tag, tag["id"])
    album = make_album(client, tag_ids=[tag["id"]], date_from="2024-01-01")
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [by_hand]})
    assert ids(client, album) == [by_tag]  # the pick is outside the range
    manual = client.get(f"/api/albums/{album['id']}/manual-photos")
    assert manual.json()["photo_ids"] == [by_hand]
    assert client.get("/api/albums/nope/manual-photos").status_code == 404


def test_sources_are_unioned(client):
    by_tag, by_person, by_hand, other = add_photo(), add_photo(), add_photo(), add_photo()
    tag = tags.create_tag("beach")
    tags.tag_photo(by_tag, tag["id"])
    person = client.post("/api/individuals", json={"name": "Ann"}).json()
    add_face(by_person, person["id"])
    album = make_album(client, tag_ids=[tag["id"]], individual_ids=[person["id"]])
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [by_hand]})
    assert set(ids(client, album)) == {by_tag, by_person, by_hand}
    assert other not in ids(client, album)


def test_membership_is_dynamic(client):
    photo = add_photo()
    tag = tags.create_tag("later")
    album = make_album(client, tag_ids=[tag["id"]])
    assert ids(client, album) == []
    tags.tag_photo(photo, tag["id"])
    assert ids(client, album) == [photo]
    assert client.get(f"/api/albums/{album['id']}").json()["photo_count"] == 1


def test_tag_match_any_vs_all(client):
    both, only_one = add_photo(), add_photo()
    t1, t2 = tags.create_tag("a"), tags.create_tag("b")
    tags.tag_photo(both, t1["id"])
    tags.tag_photo(both, t2["id"])
    tags.tag_photo(only_one, t1["id"])
    any_album = make_album(client, name="any", tag_ids=[t1["id"], t2["id"]])
    all_album = make_album(client, name="all", tag_ids=[t1["id"], t2["id"]], tag_match="all")
    assert set(ids(client, any_album)) == {both, only_one}
    assert ids(client, all_album) == [both]


def test_album_with_only_an_excluded_tag_is_everything_else(client):
    kept, dropped, undated = add_photo(datetime(2024, 1, 1)), add_photo(datetime(2024, 1, 2)), add_photo()
    tag = tags.create_tag("private")
    tags.tag_photo(dropped, tag["id"])
    album = make_album(client, excluded_tag_ids=[tag["id"]])
    assert album["excluded_tag_ids"] == [tag["id"]] and album["tag_ids"] == []
    assert ids(client, album) == [kept, undated]
    assert album["photo_count"] == 2


def test_excluded_tag_filters_every_source(client):
    by_tag, by_tag_excluded, by_hand_excluded = add_photo(), add_photo(), add_photo()
    include, exclude = tags.create_tag("beach"), tags.create_tag("blurry")
    for photo in (by_tag, by_tag_excluded):
        tags.tag_photo(photo, include["id"])
    for photo in (by_tag_excluded, by_hand_excluded):
        tags.tag_photo(photo, exclude["id"])
    album = make_album(client, tag_ids=[include["id"]], excluded_tag_ids=[exclude["id"]])
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [by_hand_excluded]})
    assert set(ids(client, album)) == {by_tag, by_tag_excluded}


def test_included_tag_overrides_exclusions_but_not_dates(client):
    family, blurry = new_tag(client, "family"), new_tag(client, "blurry")
    bob = client.post("/api/individuals", json={"name": "Bob"}).json()["id"]
    both = tagged([family, blurry], datetime(2024, 1, 2))
    with_bob = tagged([family], datetime(2024, 1, 1))
    add_face(with_bob, bob)
    old = tagged([family, blurry], datetime(2000, 1, 1))
    tagged([blurry], datetime(2024, 1, 3))
    album = make_album(
        client, tag_ids=[family], excluded_tag_ids=[blurry], excluded_individual_ids=[bob], date_from="2020-01-01"
    )
    assert ids(client, album) == [both, with_bob]
    assert old not in ids(client, album)


def test_individual_match_always_overrides_exclusions(client):
    concert = new_tag(client, "concert")
    alice, bob, carol = (
        client.post("/api/individuals", json={"name": n}).json()["id"] for n in ("Alice", "Bob", "Carol")
    )
    at_concert = tagged([concert], datetime(2024, 1, 3))
    add_face(at_concert, alice)
    with_bob = add_photo(datetime(2024, 1, 2))
    add_face(with_bob, alice)
    add_face(with_bob, bob)
    carols = add_photo(datetime(2024, 1, 1))
    add_face(carols, carol)
    album = make_album(
        client, individual_ids=[alice, carol], excluded_tag_ids=[concert], excluded_individual_ids=[bob]
    )
    assert ids(client, album) == [carols]
    assert patch(client, album, individual_match="always").status_code == 200
    assert ids(client, album) == [at_concert, with_bob, carols]
    # A child's own exclusion still beats individuals it only inherits.
    child = make_album(client, name="C", parent_id=album["id"], excluded_tag_ids=[concert])
    assert ids(client, child) == [with_bob, carols]
    assert patch(client, album, tag_match="always").status_code == 422


def test_all_match_overrides_only_when_every_included_tag_is_there(client):
    a, b, blurry = new_tag(client, "a"), new_tag(client, "b"), new_tag(client, "blurry")
    matched = tagged([a, b, blurry])
    by_hand = tagged([a, blurry])
    album = make_album(client, tag_ids=[a, b], tag_match="all", excluded_tag_ids=[blurry])
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [by_hand]})
    assert ids(client, album) == [matched]


def test_childs_exclusion_beats_an_inherited_included_tag(client):
    beach, blurry = new_tag(client, "beach"), new_tag(client, "blurry")
    sharp = tagged([beach], datetime(2024, 1, 1))
    soft = tagged([beach, blurry], datetime(2023, 1, 1))
    parent = make_album(client, name="P", tag_ids=[beach])
    child = make_album(client, name="C", parent_id=parent["id"], excluded_tag_ids=[blurry])
    assert ids(client, parent) == [sharp, soft]
    assert ids(client, child) == [sharp]


def test_excluded_tag_with_a_date_range(client):
    inside, inside_excluded = add_photo(datetime(2024, 6, 1)), add_photo(datetime(2024, 6, 2))
    add_photo(datetime(2023, 6, 1))
    tag = tags.create_tag("x")
    tags.tag_photo(inside_excluded, tag["id"])
    album = make_album(client, excluded_tag_ids=[tag["id"]], date_from="2024-01-01")
    assert ids(client, album) == [inside]


def test_tag_mode_patch_and_validation(client):
    t1, t2 = tags.create_tag("a"), tags.create_tag("b")
    album = make_album(client, tag_ids=[t1["id"]])
    # Patching only the exclusions keeps the inclusions, and vice versa.
    patched = client.patch(f"/api/albums/{album['id']}", json={"excluded_tag_ids": [t2["id"]]}).json()
    assert patched["tag_ids"] == [t1["id"]] and patched["excluded_tag_ids"] == [t2["id"]]
    patched = client.patch(f"/api/albums/{album['id']}", json={"tag_ids": []}).json()
    assert patched["tag_ids"] == [] and patched["excluded_tag_ids"] == [t2["id"]]
    # Moving a tag from exclude to include in one patch is fine; both at once isn't.
    patched = client.patch(
        f"/api/albums/{album['id']}", json={"tag_ids": [t2["id"]], "excluded_tag_ids": []}
    ).json()
    assert patched["tag_ids"] == [t2["id"]] and patched["excluded_tag_ids"] == []
    assert client.patch(f"/api/albums/{album['id']}", json={"excluded_tag_ids": [t2["id"]]}).status_code == 422
    assert client.post(
        "/api/albums", json={"name": "y", "tag_ids": [t1["id"]], "excluded_tag_ids": [t1["id"]]}
    ).status_code == 422
    # Deleting a tag removes its exclusion too.
    client.patch(f"/api/albums/{album['id']}", json={"tag_ids": [], "excluded_tag_ids": [t1["id"]]})
    client.delete(f"/api/tags/{t1['id']}")
    assert client.get(f"/api/albums/{album['id']}").json()["excluded_tag_ids"] == []


def test_individual_match_all(client):
    both, only_one = add_photo(), add_photo()
    p1 = client.post("/api/individuals", json={"name": "A"}).json()["id"]
    p2 = client.post("/api/individuals", json={"name": "B"}).json()["id"]
    add_face(both, p1)
    add_face(both, p2)
    add_face(only_one, p1)
    album = make_album(client, individual_ids=[p1, p2], individual_match="all")
    assert ids(client, album) == [both]


def test_date_range_is_inclusive_and_filters_everything(client):
    before = add_photo(datetime(2024, 5, 31, 23, 59))
    first = add_photo(datetime(2024, 6, 1, 0, 0))
    last = add_photo(datetime(2024, 6, 30, 23, 59))
    after = add_photo(datetime(2024, 7, 1, 0, 0))
    undated = add_photo()
    tag = tags.create_tag("t")
    for photo in (before, first, last, after, undated):
        tags.tag_photo(photo, tag["id"])
    album = make_album(client, tag_ids=[tag["id"]], date_from="2024-06-01", date_to="2024-06-30")
    assert set(ids(client, album)) == {first, last}
    # Manual picks outside the range are hidden too.
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [before, undated]})
    assert set(ids(client, album)) == {first, last}


def test_date_only_album_is_every_photo_in_range(client):
    inside = add_photo(datetime(2024, 6, 15))
    add_photo(datetime(2023, 6, 15))
    add_photo()
    assert ids(client, make_album(client, date_from="2024-06-15", date_to="2024-06-15")) == [inside]


def test_open_ended_range(client):
    old, new = add_photo(datetime(2020, 1, 1)), add_photo(datetime(2024, 1, 1))
    assert ids(client, make_album(client, name="from", date_from="2022-01-01")) == [new]
    assert ids(client, make_album(client, name="to", date_to="2022-01-01")) == [old]


def test_invalid_range_and_mode(client):
    assert client.post("/api/albums", json={"name": "x", "date_from": "2024-02-01", "date_to": "2024-01-01"}).status_code == 422
    assert client.post("/api/albums", json={"name": "x", "tag_match": "some"}).status_code == 422


def test_patch_is_partial_and_null_clears_a_date(client):
    album = make_album(client, date_from="2024-01-01", date_to="2024-02-01")
    patched = client.patch(f"/api/albums/{album['id']}", json={"date_to": None}).json()
    assert patched["date_from"] == "2024-01-01"
    assert patched["date_to"] is None


def test_deleting_a_tag_or_individual_or_photo_cleans_up(client):
    photo = add_photo()
    tag = tags.create_tag("x")
    person = client.post("/api/individuals", json={"name": "P"}).json()["id"]
    album = make_album(client, tag_ids=[tag["id"]], individual_ids=[person])
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo]})
    client.delete(f"/api/tags/{tag['id']}")
    client.delete(f"/api/individuals/{person}")
    client.delete(f"/api/photos/{photo}")
    after = client.get(f"/api/albums/{album['id']}").json()
    assert after["tag_ids"] == [] and after["individual_ids"] == []
    assert after["manual_photo_count"] == 0


# --- rotation time and remote access ----------------------------------------------


def test_transition_defaults_to_fade_and_validates(client):
    album = make_album(client, name="Fades")
    assert album["transition"] == "fade"
    patched = client.patch(f"/api/albums/{album['id']}", json={"transition": "zoom"})
    assert patched.json()["transition"] == "zoom"
    assert client.get(f"/api/albums/{album['id']}").json()["transition"] == "zoom"
    assert client.patch(f"/api/albums/{album['id']}", json={"transition": "spin"}).status_code == 422
    assert client.patch(f"/api/albums/{album['id']}", json={"transition": None}).json()["transition"] == "zoom"
    assert make_album(client, name="Rand", transition="random")["transition"] == "random"
    assert client.post("/api/albums", json={"name": "Bad", "transition": "spin"}).status_code == 422


def test_at_most_one_default_album(client):
    first = make_album(client, name="First")
    second = make_album(client, name="Second")
    assert first["is_default"] is False

    def defaults():
        return [a["name"] for a in client.get("/api/albums").json()["albums"] if a["is_default"]]

    assert client.patch(f"/api/albums/{first['id']}", json={"is_default": True}).json()["is_default"] is True
    assert defaults() == ["First"]
    # Choosing another moves the flag; an unrelated patch leaves it alone.
    client.patch(f"/api/albums/{second['id']}", json={"is_default": True})
    assert defaults() == ["Second"]
    client.patch(f"/api/albums/{second['id']}", json={"name": "Renamed"})
    assert defaults() == ["Renamed"]
    client.patch(f"/api/albums/{second['id']}", json={"is_default": False})
    assert defaults() == []
    # Deleting the default leaves no default behind.
    client.patch(f"/api/albums/{first['id']}", json={"is_default": True})
    client.delete(f"/api/albums/{first['id']}")
    assert defaults() == []


def test_internal_albums_are_left_out_of_the_menu_listing(client):
    album = make_album(client, name="Tablet")
    make_album(client, name="Family")
    assert album["is_internal"] is False
    url = f"/api/albums/{album['id']}"
    client.patch(url, json={"is_default": True})

    patched = client.patch(url, json={"is_internal": True}).json()
    assert patched["is_internal"] is True and patched["is_default"] is False
    assert [a["name"] for a in client.get("/api/albums").json()["albums"]] == ["Family"]
    everything = client.get("/api/albums?include_internal=true").json()["albums"]
    assert [a["name"] for a in everything] == ["Family", "Tablet"]
    # Still openable directly, and never the default while internal.
    assert client.get(url).status_code == 200
    assert client.get(f"{url}/photos").status_code == 200
    assert client.patch(url, json={"is_default": True}).status_code == 422
    assert client.patch(url, json={"is_internal": None}).json()["is_internal"] is True

    assert client.patch(url, json={"is_internal": False}).json()["is_internal"] is False
    assert len(client.get("/api/albums").json()["albums"]) == 2


def test_rotation_minutes_defaults_to_15_and_validates(client):
    album = make_album(client)
    assert album["rotation_minutes"] == 15
    patched = client.patch(f"/api/albums/{album['id']}", json={"rotation_minutes": 30})
    assert patched.json()["rotation_minutes"] == 30
    assert client.get(f"/api/albums/{album['id']}").json()["rotation_minutes"] == 30
    for bad in (0, -1, 1441):
        assert client.patch(f"/api/albums/{album['id']}", json={"rotation_minutes": bad}).status_code == 422
    # an explicit null leaves it alone
    assert client.patch(f"/api/albums/{album['id']}", json={"rotation_minutes": None}).json()["rotation_minutes"] == 30
    assert make_album(client, name="Quick", rotation_minutes=5)["rotation_minutes"] == 5
    assert client.post("/api/albums", json={"name": "Bad", "rotation_minutes": 0}).status_code == 422


def test_videos_are_never_album_members(client):
    image = add_photo(datetime(2020, 1, 1))
    video = add_photo(datetime(2020, 1, 2), media_kind="video", content_type="video/mp4")
    tag = tags.create_tag("clips")
    tags.tag_photo(image, tag["id"])
    tags.tag_photo(video, tag["id"])

    # By tag rule and by date range: the video is left out.
    by_tag = make_album(client, name="By tag", tag_ids=[tag["id"]])
    assert ids(client, by_tag) == [image]
    by_date = make_album(client, name="By date", date_from="2020-01-01", date_to="2020-01-31")
    assert ids(client, by_date) == [image]

    # Manual add skips the video, and the manual list never shows one.
    manual = make_album(client, name="Manual")
    client.post(f"/api/albums/{manual['id']}/photos/add", json={"photo_ids": [image, video]})
    assert ids(client, manual) == [image]
    assert client.get(f"/api/albums/{manual['id']}/manual-photos").json()["photo_ids"] == [image]


def test_a_video_already_picked_by_hand_is_hidden(client):
    video = add_photo(media_kind="video", content_type="video/mp4")
    album = make_album(client)
    with get_connection() as conn:
        conn.execute("INSERT INTO album_photos (album_id, photo_id) VALUES (%s, %s)", (album["id"], video))
        conn.commit()
    assert ids(client, album) == []
    assert client.get(f"/api/albums/{album['id']}/manual-photos").json()["photo_ids"] == []


def test_excluded_individual_filters_every_source(client):
    kept, by_rule, by_hand, untagged = add_photo(), add_photo(), add_photo(), add_photo()
    alice, bob = (client.post("/api/individuals", json={"name": n}).json()["id"] for n in ("Alice", "Bob"))
    for photo in (kept, by_rule):
        add_face(photo, alice)
    for photo in (by_rule, by_hand):
        add_face(photo, bob)
    album = make_album(client, individual_ids=[alice], excluded_individual_ids=[bob])
    assert album["excluded_individual_ids"] == [bob] and album["individual_ids"] == [alice]
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [by_hand]})
    assert set(ids(client, album)) == {kept}
    # patching one list leaves the other alone; an exclusion alone is the rest of the library
    client.patch(f"/api/albums/{album['id']}", json={"individual_ids": []})
    client.post(f"/api/albums/{album['id']}/photos/remove", json={"photo_ids": [by_hand]})
    assert set(ids(client, album)) == {kept, untagged}
    clash = client.patch(f"/api/albums/{album['id']}", json={"individual_ids": [bob]})
    assert clash.status_code == 422


# --- inheritance --------------------------------------------------------------


def tagged(tag_ids, when=None):
    photo_id = add_photo(when)
    for tag_id in tag_ids:
        tags.tag_photo(photo_id, tag_id)
    return photo_id


def new_tag(client, name):
    return client.post("/api/tags", json={"name": name}).json()["id"]


def patch(client, album, **body):
    return client.patch(f"/api/albums/{album['id']}", json=body)


def test_child_inherits_parent_rules_through_a_chain(client):
    beach = new_tag(client, "beach")
    old = tagged([beach], datetime(2019, 6, 1))
    new = tagged([beach], datetime(2021, 6, 1))
    root = make_album(client, name="Root", tag_ids=[beach])
    middle = make_album(client, name="Middle", parent_id=root["id"], date_from="2020-01-01")
    leaf = make_album(client, name="Leaf", parent_id=middle["id"])
    assert ids(client, root) == [new, old]
    assert ids(client, leaf) == [new]
    assert leaf["parent_id"] == middle["id"] and leaf["photo_count"] == 1
    assert leaf["tag_ids"] == []  # the response carries the album's own rules


def test_child_wins_a_tag_conflict(client):
    beach, dog = new_tag(client, "beach"), new_tag(client, "dog")
    on_beach, with_dog = tagged([beach]), tagged([dog])
    parent = make_album(client, name="P", tag_ids=[beach], excluded_tag_ids=[dog])
    child = make_album(client, name="C", parent_id=parent["id"], tag_ids=[dog], excluded_tag_ids=[beach])
    assert ids(client, parent) == [on_beach]
    assert ids(client, child) == [with_dog]


def test_childs_included_tag_beats_an_inherited_exclusion(client):
    beach, private = new_tag(client, "beach"), new_tag(client, "private")
    public = tagged([beach], datetime(2024, 1, 1))
    both = tagged([beach, private], datetime(2023, 1, 1))
    parent = make_album(client, name="P", excluded_tag_ids=[private])
    child = make_album(client, name="C", parent_id=parent["id"], tag_ids=[beach])
    assert ids(client, child) == [public, both]


def test_childs_date_wins_and_drops_a_contradicted_end(client):
    in_2019 = add_photo(datetime(2019, 6, 1))
    in_2022 = add_photo(datetime(2022, 6, 1))
    parent = make_album(client, name="P", date_from="2019-01-01", date_to="2019-12-31")
    later = make_album(client, name="C", parent_id=parent["id"], date_from="2022-01-01")
    assert ids(client, parent) == [in_2019]
    assert ids(client, later) == [in_2022]


def test_childs_manual_pick_survives_inherited_rules(client):
    private = new_tag(client, "private")
    ordinary = add_photo(datetime(2020, 1, 1))
    picked = tagged([private], datetime(2010, 1, 1))
    parent = make_album(client, name="P", excluded_tag_ids=[private], date_from="2020-01-01")
    child = make_album(client, name="C", parent_id=parent["id"])
    assert ids(client, child) == [ordinary]
    client.post(f"/api/albums/{child['id']}/photos/add", json={"photo_ids": [picked]})
    assert ids(client, child) == [ordinary, picked]
    # The child's own exclusion does remove it.
    assert patch(client, child, excluded_tag_ids=[private]).status_code == 200
    assert ids(client, child) == [ordinary]


def test_manual_picks_are_not_inherited(client):
    parent = make_album(client, name="P")
    client.post(f"/api/albums/{parent['id']}/photos/add", json={"photo_ids": [add_photo()]})
    assert ids(client, make_album(client, name="C", parent_id=parent["id"])) == []


def test_parent_validation_and_delete(client):
    parent = make_album(client, name="P")
    child = make_album(client, name="C", parent_id=parent["id"])
    assert patch(client, parent, parent_id=parent["id"]).status_code == 422
    assert patch(client, parent, parent_id=child["id"]).status_code == 422
    assert patch(client, child, parent_id="nope").status_code == 422
    assert client.post("/api/albums", json={"name": "X", "parent_id": "nope"}).status_code == 422
    assert patch(client, child, name="C2").json()["parent_id"] == parent["id"]
    blocked = client.delete(f"/api/albums/{parent['id']}")
    assert blocked.status_code == 409 and "C2" in blocked.json()["detail"]
    assert patch(client, child, parent_id=None).json()["parent_id"] is None
    assert client.delete(f"/api/albums/{parent['id']}").status_code == 204
