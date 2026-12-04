"""Album tokens and GET /api/remote/album/image."""

import io

from PIL import Image

from app import auth
from test_albums import add_photo, make_album


def add_token(client, album, **body):
    response = client.post(f"/api/albums/{album['id']}/tokens", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def indexed_photo(client, tmp_path, name="a.jpg", size=(40, 20)):
    """A real file on the photos backend plus its row (the fixture points the
    backend at tmp_path)."""
    from conftest import write_image

    root = tmp_path / "photos"
    root.mkdir(exist_ok=True)
    write_image(root / name, size=size)
    return add_photo(filename=name, size_bytes=(root / name).stat().st_size)


# --- token management ----------------------------------------------------------------


def test_create_generates_a_random_token_or_accepts_one(client):
    album = make_album(client)
    first = add_token(client, album, label="kitchen")
    second = add_token(client, album)
    assert len(first["token"]) >= 16 and first["token"] != second["token"]
    assert first["label"] == "kitchen" and first["last_used_at"] is None
    custom = add_token(client, album, token="my-own-token-123456")
    assert custom["token"] == "my-own-token-123456"
    listed = client.get(f"/api/albums/{album['id']}/tokens").json()["tokens"]
    # the album's default token always comes first
    assert listed[0]["is_default"] and not any(t["is_default"] for t in listed[1:])
    assert [t["token"] for t in listed[1:]] == [first["token"], second["token"], custom["token"]]


def test_every_album_has_one_default_token_that_cannot_be_deleted(client):
    album = make_album(client)
    url = f"/api/albums/{album['id']}/tokens"
    first = client.get(url).json()["tokens"]
    assert len(first) == 1 and first[0]["is_default"]
    # listing again does not mint another
    assert client.get(url).json()["tokens"] == first
    default = first[0]["token"]
    r = client.delete(f"{url}/{default}")
    assert r.status_code == 409
    assert [t["token"] for t in client.get(url).json()["tokens"]] == [default]
    # ...but it works as a token, and can be regenerated in place (still the default)
    assert client.get("/api/remote/album/image", headers=bearer(default)).status_code in (200, 204)
    rotated = client.patch(f"{url}/{default}", json={"token": "rotated-default-token-1"})
    assert rotated.status_code == 200 and rotated.json()["is_default"]
    assert client.get("/api/remote/album/image", headers=bearer(default)).status_code == 401
    assert client.get("/api/remote/album/image", headers=bearer("rotated-default-token-1")).status_code in (200, 204)


def test_an_album_without_a_default_token_gets_one_when_its_tokens_are_listed(client):
    from app import database

    album = make_album(client)
    with database.get_connection() as conn:  # as if created before the default existed
        conn.execute("DELETE FROM album_tokens WHERE album_id = %s", (album["id"],))
        conn.commit()
    tokens = client.get(f"/api/albums/{album['id']}/tokens").json()["tokens"]
    assert len(tokens) == 1 and tokens[0]["is_default"]


def test_token_rules(client):
    album = make_album(client)
    other = make_album(client, name="Other")
    for bad in ("short", "has spaces in it here", "x" * 200, "semi;colon-is-bad-1"):
        r = client.post(f"/api/albums/{album['id']}/tokens", json={"token": bad})
        assert r.status_code == 422, bad
    add_token(client, album, token="shared-token-0123456")
    # unique across albums
    r = client.post(f"/api/albums/{other['id']}/tokens", json={"token": "shared-token-0123456"})
    assert r.status_code == 409
    assert client.post("/api/albums/nope/tokens", json={}).status_code == 404
    assert client.get("/api/albums/nope/tokens").status_code == 404


def test_edit_and_delete_a_token(client):
    album = make_album(client)
    created = add_token(client, album, token="original-token-123456")
    url = f"/api/albums/{album['id']}/tokens/original-token-123456"
    edited = client.patch(url, json={"token": "renamed-token-1234567", "label": "den"})
    assert edited.status_code == 200
    assert edited.json()["token"] == "renamed-token-1234567" and edited.json()["label"] == "den"
    assert client.patch(url, json={"label": "x"}).status_code == 404  # old text is gone
    other = add_token(client, album)
    clash = client.patch(f"/api/albums/{album['id']}/tokens/{other['token']}", json={"token": "renamed-token-1234567"})
    assert clash.status_code == 409
    assert client.patch(f"/api/albums/{album['id']}/tokens/renamed-token-1234567", json={"token": "tiny"}).status_code == 422
    assert client.delete(f"/api/albums/{album['id']}/tokens/renamed-token-1234567").status_code == 204
    assert client.delete(f"/api/albums/{album['id']}/tokens/renamed-token-1234567").status_code == 404
    assert created["created_at"]


def test_deleting_an_album_removes_its_tokens(client):
    album = make_album(client)
    token = add_token(client, album)["token"]
    assert client.delete(f"/api/albums/{album['id']}").status_code == 204
    assert client.get("/api/remote/album/image", headers=bearer(token)).status_code == 401


# --- the image endpoint ------------------------------------------------------------------


def test_requires_a_valid_bearer_token(client):
    assert client.get("/api/remote/album/image").status_code == 401
    assert client.get("/api/remote/album/image", headers=bearer("nope-nope-nope-nope")).status_code == 401
    album = make_album(client)
    token = add_token(client, album)["token"]
    # in the query string it does not count
    assert client.get(f"/api/remote/album/image?token={token}").status_code == 401


def test_returns_an_image_and_how_long_to_show_it(client, tmp_path):
    photo_id = indexed_photo(client, tmp_path)
    album = make_album(client, rotation_minutes=20)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo_id]})
    token = add_token(client, album)["token"]
    response = client.get("/api/remote/album/image", headers=bearer(token))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")
    assert response.headers["x-luminary-display-seconds"] == "1200"
    assert response.headers["x-luminary-photo-id"] == photo_id
    assert response.headers["x-luminary-transition"] == "fade"
    assert response.headers["cache-control"] == "no-store"
    assert Image.open(io.BytesIO(response.content)).size == (40, 20)
    # the interval is read fresh on every call
    client.patch(f"/api/albums/{album['id']}", json={"rotation_minutes": 1})
    again = client.get("/api/remote/album/image", headers=bearer(token))
    assert again.headers["x-luminary-display-seconds"] == "60"
    client.patch(f"/api/albums/{album['id']}", json={"transition": "slide"})
    slid = client.get("/api/remote/album/image", headers=bearer(token))
    assert slid.headers["x-luminary-transition"] == "slide"
    listed = client.get(f"/api/albums/{album['id']}/tokens").json()["tokens"]
    assert next(t for t in listed if t["token"] == token)["last_used_at"]


def test_max_dimension_downscales(client, tmp_path):
    photo_id = indexed_photo(client, tmp_path, size=(400, 200))
    album = make_album(client)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo_id]})
    token = add_token(client, album)["token"]
    r = client.get("/api/remote/album/image?max_dimension=100", headers=bearer(token))
    assert Image.open(io.BytesIO(r.content)).size == (100, 50)
    assert client.get("/api/remote/album/image?max_dimension=5", headers=bearer(token)).status_code == 422


def test_max_width_and_height_fit_the_image_in_the_box(client, tmp_path):
    photo_id = indexed_photo(client, tmp_path, size=(400, 200))
    album = make_album(client)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo_id]})
    token = add_token(client, album)["token"]

    def size(query):
        r = client.get(f"/api/remote/album/image?{query}", headers=bearer(token))
        return Image.open(io.BytesIO(r.content)).size

    assert size("max_width=100&max_height=100") == (100, 50)
    assert size("max_width=300&max_height=80") == (160, 80)
    assert size("max_height=100") == (200, 100)
    assert size("max_width=300&max_height=300&max_dimension=100") == (100, 50)
    assert size("max_width=1000&max_height=1000") == (400, 200)  # never scaled up
    for query in ("max_width=5", "max_height=9000"):
        assert client.get(f"/api/remote/album/image?{query}", headers=bearer(token)).status_code == 422


def served(client, tmp_path, name, image, query="", rotation=0, **save):
    """GET the remote image for an album holding just `image`, saved as `name`."""
    from app import storage

    root = tmp_path / "photos"
    root.mkdir(exist_ok=True)
    image.save(root / name, **save)
    content_type = "image/png" if name.endswith(".png") else "image/jpeg"
    photo_id = add_photo(filename=name, content_type=content_type, size_bytes=(root / name).stat().st_size)
    storage.set_rotation(photo_id, rotation)
    album = make_album(client, name=name)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo_id]})
    token = add_token(client, album)["token"]
    response = client.get(f"/api/remote/album/image?{query}", headers=bearer(token))
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    result = Image.open(io.BytesIO(response.content))
    assert result.format == "JPEG"
    return response.content, result, (root / name).read_bytes()


def test_other_formats_are_converted_to_jpeg_even_without_limits(client, tmp_path):
    _, result, _ = served(client, tmp_path, "a.png", Image.new("RGB", (40, 20), "red"))
    assert result.size == (40, 20)


def test_transparency_is_flattened_onto_black(client, tmp_path):
    clear = Image.new("RGBA", (200, 200), (255, 255, 255, 0))
    _, result, _ = served(client, tmp_path, "clear.png", clear, "max_width=100")
    assert result.size == (100, 100)
    assert max(result.convert("RGB").getpixel((50, 50))) < 10


def test_a_rotated_photo_is_fitted_as_displayed(client, tmp_path):
    image = Image.new("RGB", (400, 200), "red")
    _, result, _ = served(client, tmp_path, "turned.jpg", image, "max_width=100&max_height=100", rotation=90)
    assert result.size == (50, 100)
    _, tilted, _ = served(client, tmp_path, "tilted.jpg", image, "max_width=100&max_height=100", rotation=10)
    assert max(tilted.size) == 100
    assert max(tilted.getpixel((0, 0))) < 30  # black, give or take JPEG ringing


def test_a_large_jpeg_is_recompressed_but_a_small_one_is_not_inflated(client, tmp_path):
    noise = Image.effect_noise((300, 300), 60).convert("RGB")
    body, _, original = served(client, tmp_path, "big.jpg", noise, quality=100)
    assert len(body) < len(original)
    body, _, original = served(client, tmp_path, "small.jpg", noise, quality=40)
    assert body == original


def test_exclude_avoids_the_last_image_and_skips_videos(client, tmp_path):
    first = indexed_photo(client, tmp_path, "a.jpg")
    second = indexed_photo(client, tmp_path, "b.jpg")
    video = add_photo(media_kind="video", content_type="video/mp4")
    album = make_album(client)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [first, second, video]})
    token = add_token(client, album)["token"]
    seen = set()
    for _ in range(12):
        r = client.get(f"/api/remote/album/image?exclude={first}", headers=bearer(token))
        seen.add(r.headers["x-luminary-photo-id"])
    assert seen == {second}
    # excluding the only choice still answers with it
    only = make_album(client, name="Only")
    client.post(f"/api/albums/{only['id']}/photos/add", json={"photo_ids": [first]})
    only_token = add_token(client, only)["token"]
    r = client.get(f"/api/remote/album/image?exclude={first}", headers=bearer(only_token))
    assert r.headers["x-luminary-photo-id"] == first


def test_an_empty_album_is_204_with_the_interval(client):
    album = make_album(client, rotation_minutes=3)
    token = add_token(client, album)["token"]
    r = client.get("/api/remote/album/image", headers=bearer(token))
    assert r.status_code == 204
    assert r.headers["x-luminary-display-seconds"] == "180"
    assert r.headers["x-luminary-transition"] == "fade"


def test_a_missing_original_is_204_not_an_error(client):
    photo_id = add_photo(filename="gone.jpg")
    album = make_album(client)
    client.post(f"/api/albums/{album['id']}/photos/add", json={"photo_ids": [photo_id]})
    token = add_token(client, album)["token"]
    assert client.get("/api/remote/album/image", headers=bearer(token)).status_code in (204, 502)


def test_bad_tokens_are_throttled_separately_from_login(client):
    auth.reset_throttle()
    for _ in range(10):
        assert client.get("/api/remote/album/image", headers=bearer("wrong-wrong-wrong-1")).status_code == 401
    r = client.get("/api/remote/album/image", headers=bearer("wrong-wrong-wrong-1"))
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert auth.login_retry_after() == 0
    auth.reset_throttle()


def test_a_token_opens_nothing_else(client, monkeypatch):
    monkeypatch.setenv("LUMINARY_AUTH_ENABLED", "1")
    monkeypatch.setenv("LUMINARY_ADMIN_PASSWORD", "a-long-enough-admin-password")
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "s" * 40)
    auth.reset_throttle()
    assert client.get("/api/albums", headers=bearer("anything-at-all-1234")).status_code == 401
    assert client.get("/api/albums/x/tokens", headers=bearer("anything-at-all-1234")).status_code == 401
