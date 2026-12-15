from conftest import sync_and_wait, write_image

from app import database, storage


def test_connections_are_reused_not_reopened(client):
    pool = database._get_pool()
    before = pool.get_stats()["connections_num"]
    for _ in range(20):
        with database.get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
    # Twenty operations, no growth beyond the pool's own size.
    assert pool.get_stats()["connections_num"] <= max(before, 1) + 1
    assert database._get_pool() is pool


def test_uncommitted_work_is_rolled_back_and_connection_is_clean(client):
    with database.get_connection() as conn:
        conn.execute("CREATE TEMP TABLE pool_probe (x int)")
        conn.execute("INSERT INTO pool_probe VALUES (1)")
        # no commit
    with database.get_connection() as conn:
        # Same physical connection (min_size 2 may hand out either); the
        # point is it is returned idle and usable, not mid-transaction.
        assert conn.info.transaction_status.name == "IDLE"
        conn.execute("SELECT 1")


def test_thumbnail_is_one_query_without_a_cached_copy(client, tmp_path, monkeypatch):
    write_image(tmp_path / "photos" / "a.jpg")
    sync_and_wait(client)
    photo = client.get("/api/photos").json()["photos"][0]

    def no_etag_lookup(_photo_id):
        raise AssertionError("etag-only query used for a first load")

    real_etag = storage.get_thumbnail_etag
    monkeypatch.setattr(storage, "get_thumbnail_etag", no_etag_lookup)
    response = client.get(f"/api/photos/{photo['id']}/thumbnail?v=x")
    assert response.status_code == 200
    etag = response.headers["etag"]
    assert "immutable" in response.headers["cache-control"]
    monkeypatch.setattr(storage, "get_thumbnail_etag", real_etag)
    assert client.get("/api/photos/nope/thumbnail").status_code == 404

    # Revalidation still answers 304 from the tag alone.
    def no_blob(_photo_id):
        raise AssertionError("blob read for a matching If-None-Match")

    monkeypatch.setattr(storage, "get_thumbnail_for_display", no_blob)
    again = client.get(f"/api/photos/{photo['id']}/thumbnail?v=x", headers={"If-None-Match": etag})
    assert again.status_code == 304
