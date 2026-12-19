"""Authentication and authorization (docs/security.md)."""

import json
import os

import pytest

from app import auth, chat

ADMIN_PW = "correct-horse-admin"
GUEST_PW = "plain-guest-pass"
EDITOR_PW = "plain-editor-pass"
SECRET = "s" * 32


def _auth_env(monkeypatch, *, guest_mode, guest_password=GUEST_PW):
    monkeypatch.setenv("LUMINARY_AUTH_ENABLED", "true")
    monkeypatch.setenv("LUMINARY_GUEST_MODE_ENABLED", "true" if guest_mode else "false")
    monkeypatch.setenv("LUMINARY_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", SECRET)
    if guest_password:
        monkeypatch.setenv("LUMINARY_GUEST_PASSWORD", guest_password)
    else:
        monkeypatch.delenv("LUMINARY_GUEST_PASSWORD", raising=False)
    auth.reset_throttle()


@pytest.fixture
def guest_mode_client(client, monkeypatch):
    _auth_env(monkeypatch, guest_mode=True)
    return client


@pytest.fixture
def login_required_client(client, monkeypatch):
    _auth_env(monkeypatch, guest_mode=False)
    return client


def _login(client, password):
    return client.post("/api/auth/login", json={"password": password})


# --- the policy table covers the app exactly ---------------------------------


def _app_routes():
    from app.main import app

    return {
        (method, route.path)
        for route in app.routes
        if getattr(route, "methods", None) and route.path.startswith("/api")
        for method in route.methods - {"HEAD", "OPTIONS"}
    }


def test_every_route_has_a_policy_and_no_policy_is_stale():
    routes = _app_routes()
    assert routes - set(auth.ROUTE_POLICY) == set(), "route(s) with no auth policy"
    assert set(auth.ROUTE_POLICY) - routes == set(), "policy for a route that doesn't exist"


def test_every_mutation_is_admin_only_except_the_allowlist():
    for (method, path), level in auth.ROUTE_POLICY.items():
        if method != "GET" and (method, path) not in auth.NON_ADMIN_MUTATIONS:
            assert level == auth.ADMIN_ONLY, f"{method} {path} must be admin-only"


def test_a_route_without_a_policy_is_refused_even_for_an_admin(client, monkeypatch):
    from app.main import app

    @app.get("/api/_unlisted_test_route")
    def unlisted():
        return {"ok": True}

    try:
        assert client.get("/api/_unlisted_test_route").status_code == 403
    finally:
        app.router.routes = [r for r in app.router.routes if getattr(r, "path", "") != "/api/_unlisted_test_route"]


# --- auth disabled -----------------------------------------------------------------


def test_auth_disabled_everyone_is_admin(client):
    session = client.get("/api/auth/session").json()
    assert session["auth_enabled"] is False
    assert session["role"] == "admin"
    assert client.post("/api/tags", json={"name": "beach"}).status_code == 201
    assert client.get("/api/jobs").status_code == 200


# --- guest mode on ---------------------------------------------------------------


def test_anonymous_visitor_is_a_guest_who_can_read(guest_mode_client):
    session = guest_mode_client.get("/api/auth/session").json()
    assert session == {
        "auth_enabled": True,
        "guest_mode": True,
        "authenticated": True,
        "role": "guest",
        "display_name": "Guest",
        "methods": ["password"],
        "signed_in": False,
    }
    assert guest_mode_client.get("/api/photos").status_code == 200
    assert guest_mode_client.get("/api/tags").status_code == 200
    assert guest_mode_client.get("/api/individuals").status_code == 200
    assert guest_mode_client.get("/api/trips").status_code == 200


def test_guest_cannot_change_anything(guest_mode_client):
    c = guest_mode_client
    for method, path in [
        ("post", "/api/tags"),
        ("post", "/api/individuals"),
        ("post", "/api/individual-groups"),
        ("post", "/api/jobs/cancel"),
        ("post", "/api/trips"),
        ("post", "/api/homes"),
        ("post", "/api/trips/merge"),
        ("post", "/api/albums"),
        ("patch", "/api/albums/x"),
        ("delete", "/api/albums/x"),
        ("post", "/api/albums/x/photos/add"),
        ("delete", "/api/purge"),
        ("delete", "/api/photos/x"),
        ("put", "/api/photos/x/rotation"),
        ("post", "/api/photos/x/tags/y"),
        ("delete", "/api/faces/x/tag"),
        ("patch", "/api/tags/x"),
        ("post", "/api/photos"),
    ]:
        response = getattr(c, method)(path, **({"json": {}} if method in ("post", "put", "patch") else {}))
        assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


def test_guest_cannot_read_manage_page_data(guest_mode_client):
    c = guest_mode_client
    for path in [
        "/api/jobs",
        "/api/homes",
        "/api/trips?status=dismissed",
        "/api/individuals/x/faces",
        "/api/individuals/x/rejections",
        "/api/faces/x/thumbnail",
        "/api/rejections/x/thumbnail",
        "/api/duplicates/csv",
        "/api/photos/duplicates/csv",
        "/api/tags/x/photos/csv",
    ]:
        assert c.get(path).status_code == 403, path


def test_login_as_admin_unlocks_everything(guest_mode_client):
    response = _login(guest_mode_client, ADMIN_PW)
    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert guest_mode_client.post("/api/tags", json={"name": "beach"}).status_code == 201
    assert guest_mode_client.get("/api/jobs").status_code == 200
    assert guest_mode_client.get("/api/trips?status=dismissed").status_code == 200


def test_logout_returns_to_guest(guest_mode_client):
    _login(guest_mode_client, ADMIN_PW)
    result = guest_mode_client.post("/api/auth/logout").json()
    assert result["role"] == "guest"
    assert guest_mode_client.post("/api/tags", json={"name": "x"}).status_code == 403


def test_guest_password_signs_in_as_guest_not_admin(guest_mode_client):
    assert _login(guest_mode_client, GUEST_PW).json()["role"] == "guest"
    assert guest_mode_client.post("/api/tags", json={"name": "x"}).status_code == 403


# --- guest mode off ------------------------------------------------------------------


def test_login_required_blocks_everything_but_the_public_routes(login_required_client):
    c = login_required_client
    assert c.get("/api/health").status_code == 200
    session = c.get("/api/auth/session").json()
    assert session["authenticated"] is False and session["role"] is None
    assert c.get("/api/photos").status_code == 401
    assert c.get("/api/photos/x/thumbnail").status_code == 401
    assert c.post("/api/chat", json={"message": "hi"}).status_code == 401
    assert c.post("/api/tags", json={"name": "x"}).status_code == 401


def test_unknown_password_is_refused_without_a_session(login_required_client):
    response = _login(login_required_client, "nope")
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert login_required_client.get("/api/photos").status_code == 401


def test_admin_password_makes_an_admin(login_required_client):
    assert _login(login_required_client, ADMIN_PW).json()["role"] == "admin"
    assert login_required_client.get("/api/photos").status_code == 200
    assert login_required_client.post("/api/tags", json={"name": "x"}).status_code == 201


def test_guest_password_makes_a_guest(login_required_client):
    assert _login(login_required_client, GUEST_PW).json()["role"] == "guest"
    assert login_required_client.get("/api/photos").status_code == 200
    assert login_required_client.post("/api/tags", json={"name": "x"}).status_code == 403


def test_without_a_guest_password_only_the_admin_gets_in(client, monkeypatch):
    _auth_env(monkeypatch, guest_mode=False, guest_password=None)
    assert _login(client, GUEST_PW).status_code == 401
    assert _login(client, "").status_code == 401
    assert _login(client, ADMIN_PW).status_code == 200


# --- sessions ------------------------------------------------------------------------


def test_forged_and_tampered_cookies_are_ignored(login_required_client, monkeypatch):
    c = login_required_client
    guest_token = auth.create_session(auth.Principal("guest", auth.GUEST, "password"))
    payload, signature = guest_token.split(".")
    admin_payload = auth.create_session(auth.Principal("admin", auth.ADMIN, "password")).split(".")[0]
    for token in [
        f"{admin_payload}.{signature}",  # admin payload, guest signature
        guest_token + "x",
        "garbage",
        "a.b.c",
        "",
    ]:
        c.cookies.set(auth.SESSION_COOKIE, token)
        assert c.get("/api/photos").status_code == 401, token
    # A token signed with a different secret is no good either.
    other = auth.create_session(auth.Principal("admin", auth.ADMIN, "password"))
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "z" * 32)
    c.cookies.set(auth.SESSION_COOKIE, other)
    assert c.get("/api/photos").status_code == 401


def test_session_expires(monkeypatch):
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", SECRET)
    token = auth.create_session(auth.Principal("admin", auth.ADMIN, "password"), now=1_000)
    assert auth.read_session(token, now=1_000 + 60).role == auth.ADMIN
    assert auth.read_session(token, now=1_000 + 13 * 3600) is None


def test_failed_logins_are_throttled(login_required_client):
    for _ in range(10):
        assert _login(login_required_client, "wrong").status_code == 401
    blocked = _login(login_required_client, ADMIN_PW)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0
    auth.reset_throttle()
    assert _login(login_required_client, ADMIN_PW).status_code == 200


def test_cookie_is_secure_behind_https(login_required_client):
    response = login_required_client.post(
        "/api/auth/login", json={"password": ADMIN_PW}, headers={"X-Forwarded-Proto": "https"}
    )
    assert "secure" in response.headers["set-cookie"].lower()


# --- startup validation -----------------------------------------------------------------


def test_startup_refuses_a_bad_configuration(monkeypatch):
    monkeypatch.setenv("LUMINARY_AUTH_ENABLED", "true")
    monkeypatch.delenv("LUMINARY_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("LUMINARY_GUEST_PASSWORD", raising=False)
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", SECRET)
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
        auth.validate_config()
    monkeypatch.setenv("LUMINARY_ADMIN_PASSWORD", ADMIN_PW)
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "short")
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        auth.validate_config()
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", SECRET)
    monkeypatch.setenv("LUMINARY_GUEST_PASSWORD", ADMIN_PW)
    with pytest.raises(RuntimeError, match="differ"):
        auth.validate_config()
    monkeypatch.setenv("LUMINARY_GUEST_PASSWORD", GUEST_PW)
    auth.validate_config()


def test_disabled_auth_needs_no_secrets(monkeypatch):
    monkeypatch.delenv("LUMINARY_AUTH_ENABLED", raising=False)
    auth.validate_config()


# --- sidebar data guests need ----------------------------------------------------------------


def test_guest_can_list_an_individuals_photo_ids(guest_mode_client):
    created = None
    _login(guest_mode_client, ADMIN_PW)
    created = guest_mode_client.post("/api/individuals", json={"name": "Ann"}).json()
    guest_mode_client.post("/api/auth/logout")
    response = guest_mode_client.get(f"/api/individuals/{created['id']}/photos")
    assert response.status_code == 200
    assert response.json() == {"photo_ids": []}
    assert guest_mode_client.get("/api/individuals/nope/photos").status_code == 404


# --- chat: the LLM can't be used to get around roles --------------------------------------------


def test_every_chat_tool_declares_a_role():
    assert set(chat._TOOL_ROLES) == set(chat._TOOL_HANDLERS)
    assert all(role in (auth.GUEST, auth.EDITOR, auth.ADMIN) for role in chat._TOOL_ROLES.values())
    offered = {tool["function"]["name"] for tool in chat._SEARCH_TOOLS + [chat._LOCATE_OBJECT_TOOL]}
    assert offered <= set(chat._TOOL_ROLES)


# What a route's policy demands, as the least chat role that satisfies it.
_POLICY_ROLE = {auth.USER: auth.GUEST, auth.EDITOR_UP: auth.EDITOR, auth.ADMIN_ONLY: auth.ADMIN}


def test_no_chat_tool_reads_data_its_role_could_not_get_from_the_api():
    assert set(chat._TOOL_DATA_ROUTES) == set(chat._TOOL_ROLES)
    for tool, routes in chat._TOOL_DATA_ROUTES.items():
        for route in routes:
            assert route in auth.ROUTE_POLICY, f"{tool}: {route} is not a route"
            needed = _POLICY_ROLE[auth.ROUTE_POLICY[route]]
            assert auth.role_allows(chat._TOOL_ROLES[tool], needed), (
                f"{tool} is open to {chat._TOOL_ROLES[tool]} but reads data {route} gives only to {needed}"
            )


def _offered(role, photo_bytes=b"photo"):
    turn = chat._Turn(photo_bytes, role=role)
    return chat._chat_tools(0, turn).get("tools", [])


@pytest.mark.parametrize("role", [auth.GUEST, auth.EDITOR, auth.ADMIN])
def test_offered_tool_descriptions_only_name_offered_tools(monkeypatch, role):
    monkeypatch.setattr(chat, "_object_search_available", lambda: True)
    offered = _offered(role)
    names = {tool["function"]["name"] for tool in offered}
    text = json.dumps(offered)
    for other in set(chat._TOOL_ROLES) - names:
        assert other not in text, f"{role} is told about {other} without being offered it"


def test_a_restricted_tool_is_hidden_from_descriptions_and_results_too(monkeypatch):
    """If a tool is above a caller's role, the model neither gets it nor is
    pointed at it in another tool's result."""
    monkeypatch.setattr(chat, "_object_search_available", lambda: True)
    monkeypatch.setitem(chat._TOOL_ROLES, "list_tags", auth.ADMIN)
    monkeypatch.setattr(chat.storage, "search_photos_by_tag", lambda name, **kwargs: ([], []))
    call = {"id": "1", "name": "search_photos_by_tag", "arguments": '{"name": "nope"}'}

    assert "list_tags" not in {t["function"]["name"] for t in _offered(auth.GUEST)}
    assert "list_tags" not in chat._run_tool_call(call, chat._Turn(None, role=auth.GUEST))
    assert "list_tags" in chat._run_tool_call(call, chat._Turn(None, role=auth.ADMIN))


@pytest.mark.parametrize("tool", sorted(chat._TOOL_ROLES))
def test_every_tool_is_refused_without_a_sufficient_role(monkeypatch, tool):
    """Each real tool, raised to admin-only, is neither offered to nor run
    for a guest, whatever the model asks for."""
    monkeypatch.setattr(chat, "_object_search_available", lambda: True)
    monkeypatch.setitem(chat._TOOL_ROLES, tool, auth.ADMIN)
    ran = []
    monkeypatch.setitem(chat._TOOL_HANDLERS, tool, lambda arguments, turn: ran.append(tool) or "ran")

    assert tool not in {t["function"]["name"] for t in _offered(auth.GUEST)}
    result = chat._run_tool_call({"id": "1", "name": tool, "arguments": "{}"}, chat._Turn(b"photo", role=auth.GUEST))
    assert "Not permitted" in result
    assert ran == []


def test_a_chat_tool_needing_admin_is_refused_for_a_guest(monkeypatch):
    calls = []
    monkeypatch.setitem(chat._TOOL_HANDLERS, "change_something", lambda arguments, turn: calls.append(arguments) or "changed")
    monkeypatch.setitem(chat._TOOL_ROLES, "change_something", auth.ADMIN)
    call = {"id": "1", "name": "change_something", "arguments": "{}"}

    guest_turn = chat._Turn(None, role=auth.GUEST)
    assert "Not permitted" in chat._run_tool_call(call, guest_turn)
    assert calls == []
    # No role given is the least privilege, not the most.
    assert "Not permitted" in chat._run_tool_call(call, chat._Turn(None))
    assert chat._run_tool_call(call, chat._Turn(None, role=auth.ADMIN)) == "changed"
    assert calls == [{}]


def test_a_tool_with_no_declared_role_is_refused(monkeypatch):
    monkeypatch.setitem(chat._TOOL_HANDLERS, "undeclared", lambda arguments, turn: "ran")
    call = {"id": "1", "name": "undeclared", "arguments": "{}"}
    assert "Not permitted" in chat._run_tool_call(call, chat._Turn(None, role=auth.ADMIN))


def test_tools_offered_to_the_model_are_filtered_by_role(monkeypatch):
    monkeypatch.setitem(chat._TOOL_ROLES, "search_photos_by_tag", auth.ADMIN)
    guest_names = {t["function"]["name"] for t in chat._chat_tools(0, chat._Turn(None, role=auth.GUEST))["tools"]}
    admin_names = {t["function"]["name"] for t in chat._chat_tools(0, chat._Turn(None, role=auth.ADMIN))["tools"]}
    assert "search_photos_by_tag" not in guest_names
    assert "search_photos_by_tag" in admin_names


def test_chat_route_passes_the_callers_role_not_the_clients(guest_mode_client, monkeypatch):
    seen = []

    def fake_ask(photo_bytes, content_type, message, history, search_list=None, role=None, **_):
        seen.append(role)
        return iter([{"text": "ok"}])

    monkeypatch.setattr(chat, "ask_events", fake_ask)
    body = {"message": "hi", "history": [], "role": "admin"}
    assert guest_mode_client.post("/api/chat", json=body).status_code == 200
    _login(guest_mode_client, ADMIN_PW)
    assert guest_mode_client.post("/api/chat", json=body).status_code == 200
    assert seen == ["guest", "admin"]


def test_about_deployment_details_are_admin_only(guest_mode_client):
    guest = guest_mode_client.get("/api/about").json()
    assert guest["photos_source"] is None and guest["database_host"] is None
    assert guest["year"]
    _login(guest_mode_client, ADMIN_PW)
    admin = guest_mode_client.get("/api/about").json()
    assert admin["photos_source"] and admin["database_host"]


# --- editor role -----------------------------------------------------------------


@pytest.fixture
def editor_client(client, monkeypatch):
    _auth_env(monkeypatch, guest_mode=True)
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", EDITOR_PW)
    assert _login(client, EDITOR_PW).status_code == 200
    return client


def test_editor_password_signs_in_as_editor(client, monkeypatch):
    _auth_env(monkeypatch, guest_mode=True)
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", EDITOR_PW)
    response = _login(client, EDITOR_PW)
    assert response.status_code == 200
    assert response.json()["role"] == "editor"
    assert client.get("/api/auth/session").json()["role"] == "editor"


def test_editor_can_correct_faces_but_not_create_individuals_or_groups(editor_client):
    c = editor_client
    # Past the policy check: the face doesn't exist, so a 404, not a 403.
    assert c.post("/api/faces/nope/tag", json={"person_id": "nope"}).status_code == 404
    assert c.delete("/api/faces/nope/tag").status_code == 404
    assert c.get("/api/individuals/nope/faces").status_code == 404
    assert c.get("/api/faces/nope/thumbnail").status_code == 404
    for method, path in [
        ("post", "/api/individuals"),
        ("patch", "/api/individuals/x"),
        ("delete", "/api/individuals/x"),
        ("post", "/api/individual-groups"),
        ("patch", "/api/individual-groups/x"),
        ("delete", "/api/individual-groups/x"),
        ("post", "/api/tags"),
        ("delete", "/api/purge"),
        ("delete", "/api/photos/x"),
        ("put", "/api/photos/x/rotation"),
        ("delete", "/api/rejections/x"),
        ("get", "/api/jobs"),
        ("get", "/api/individuals/x/rejections"),
    ]:
        response = getattr(c, method)(path, **({"json": {}} if method in ("post", "put", "patch") else {}))
        assert response.status_code == 403, f"{method} {path} -> {response.status_code}"


def test_editor_can_manage_albums(editor_client):
    c = editor_client
    album = c.post("/api/albums", json={"name": "Trip"})
    assert album.status_code == 201
    album_id = album.json()["id"]
    assert c.patch(f"/api/albums/{album_id}", json={"name": "Trip 2"}).status_code == 200
    assert c.post(f"/api/albums/{album_id}/photos/add", json={"photo_ids": []}).status_code == 200
    assert c.get(f"/api/albums/{album_id}/photos").status_code == 200
    assert c.delete(f"/api/albums/{album_id}").status_code == 204


def test_guest_can_read_but_not_change_albums(guest_mode_client):
    assert guest_mode_client.get("/api/albums").status_code == 200
    assert guest_mode_client.get("/api/albums/x/manual-photos").status_code == 403


def test_guest_cannot_correct_faces(guest_mode_client):
    c = guest_mode_client
    assert c.post("/api/faces/x/tag", json={"person_id": "y"}).status_code == 403
    assert c.delete("/api/faces/x/tag").status_code == 403
    assert c.get("/api/individuals/x/faces").status_code == 403
    assert c.get("/api/faces/x/thumbnail").status_code == 403


def test_editor_password_must_differ_from_the_others(monkeypatch):
    _auth_env(monkeypatch, guest_mode=True)
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", ADMIN_PW)
    with pytest.raises(RuntimeError):
        auth.validate_config()
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", GUEST_PW)
    with pytest.raises(RuntimeError):
        auth.validate_config()
    monkeypatch.setenv("LUMINARY_EDITOR_PASSWORD", EDITOR_PW)
    auth.validate_config()


def test_editor_ranks_between_guest_and_admin():
    assert auth.role_allows(auth.EDITOR, auth.GUEST)
    assert not auth.role_allows(auth.GUEST, auth.EDITOR)
    assert not auth.role_allows(auth.EDITOR, auth.ADMIN)
    assert auth.role_allows(auth.ADMIN, auth.EDITOR)


def test_cookie_path_follows_forwarded_prefix(guest_mode_client):
    response = guest_mode_client.post(
        "/api/auth/login", json={"password": ADMIN_PW}, headers={"X-Forwarded-Prefix": "/luminary"}
    )
    assert "path=/luminary" in response.headers["set-cookie"].lower()


def test_cookie_path_ignores_a_malformed_prefix(guest_mode_client):
    response = guest_mode_client.post(
        "/api/auth/login", json={"password": ADMIN_PW}, headers={"X-Forwarded-Prefix": "/x;Domain=evil"}
    )
    assert "path=/;" in response.headers["set-cookie"].lower() or "path=/" in response.headers["set-cookie"].lower()
    assert "evil" not in response.headers["set-cookie"].lower()


# --- LUMINARY_AUTH_MODE / OIDC config (no database needed) ---------------------


def _clear_auth_env(monkeypatch):
    for name in (
        "LUMINARY_AUTH_MODE", "LUMINARY_AUTH_ENABLED", "LUMINARY_OIDC_ISSUER", "LUMINARY_OIDC_CLIENT_ID",
        "LUMINARY_OIDC_CLIENT_SECRET", "LUMINARY_OIDC_ADMIN_GROUP", "LUMINARY_OIDC_EDITOR_GROUP",
        "LUMINARY_OIDC_GUEST_GROUP", "LUMINARY_ADMIN_PASSWORD", "LUMINARY_SESSION_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


def _oidc_env(monkeypatch):
    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "oidc")
    monkeypatch.setenv("LUMINARY_OIDC_ISSUER", "https://sso.test/realms/home")
    monkeypatch.setenv("LUMINARY_OIDC_CLIENT_ID", "luminary")
    monkeypatch.setenv("LUMINARY_OIDC_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "x" * 40)


def test_auth_mode_follows_the_legacy_flag_when_unset(monkeypatch):
    from app import config

    _clear_auth_env(monkeypatch)
    assert config.get_auth_mode() == "off" and not config.get_auth_enabled()
    monkeypatch.setenv("LUMINARY_AUTH_ENABLED", "true")
    assert config.get_auth_mode() == "password" and config.get_auth_enabled()
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "oidc")
    assert config.get_auth_mode() == "oidc"
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "off")
    assert not config.get_auth_enabled()


def test_unknown_auth_mode_is_refused(monkeypatch):
    from app import config

    _clear_auth_env(monkeypatch)
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "sso")
    with pytest.raises(RuntimeError, match="LUMINARY_AUTH_MODE"):
        config.get_auth_mode()


def test_oidc_config_validates(monkeypatch):
    _oidc_env(monkeypatch)
    auth.validate_config()  # complete: starts


@pytest.mark.parametrize(
    "missing", ["LUMINARY_OIDC_ISSUER", "LUMINARY_OIDC_CLIENT_ID", "LUMINARY_OIDC_CLIENT_SECRET", "LUMINARY_SESSION_SECRET"]
)
def test_oidc_config_refuses_to_start_when_incomplete(monkeypatch, missing):
    _oidc_env(monkeypatch)
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        auth.validate_config()


def test_oidc_config_rejects_plain_http_issuer_and_clashing_groups(monkeypatch):
    _oidc_env(monkeypatch)
    monkeypatch.setenv("LUMINARY_OIDC_ISSUER", "http://sso.test/realms/home")
    with pytest.raises(RuntimeError, match="https"):
        auth.validate_config()
    _oidc_env(monkeypatch)
    monkeypatch.setenv("LUMINARY_OIDC_EDITOR_GROUP", "/luminary-admins")
    with pytest.raises(RuntimeError, match="differ"):
        auth.validate_config()


def test_oidc_mode_does_not_need_the_shared_passwords(monkeypatch):
    _oidc_env(monkeypatch)
    assert "LUMINARY_ADMIN_PASSWORD" not in os.environ
    auth.validate_config()


# --- guest mode limited to some hostnames (LUMINARY_GUEST_HOSTS) -------------


@pytest.mark.parametrize(
    "headers,is_guest",
    [
        ({"x-forwarded-host": "evolved"}, True),
        ({"x-forwarded-host": "Evolved.Home.Example.com:443"}, True),
        ({"host": "evolved"}, True),
        ({"x-forwarded-host": "my.example.com:24348"}, False),
        # The forwarded name wins over the proxy's own Host.
        ({"host": "evolved", "x-forwarded-host": "my.example.com"}, False),
        # An internal name appended to (or before) another doesn't count.
        ({"x-forwarded-host": "evolved, my.example.com"}, False),
        ({"x-forwarded-host": "my.example.com, evolved"}, False),
        ({"x-forwarded-host": "evolved.attacker.example"}, False),
        ({}, False),  # the test client's own "testserver"
        # The edge proxy's own header wins over what an ingress rewrote.
        ({"x-luminary-host": "evolved", "x-forwarded-host": "luminary.evolved.example.com"}, True),
        ({"x-luminary-host": "my.example.com:24348", "x-forwarded-host": "evolved"}, False),
        ({"x-luminary-host": "evolved, my.example.com"}, False),
    ],
)
def test_guests_only_on_listed_hosts(guest_mode_client, monkeypatch, headers, is_guest):
    monkeypatch.setenv("LUMINARY_GUEST_HOSTS", "evolved, evolved.home.example.com")

    session = guest_mode_client.get("/api/auth/session", headers=headers).json()

    assert (session["authenticated"], session["guest_mode"]) == (is_guest, is_guest)
    assert guest_mode_client.get("/api/photos", headers=headers).status_code == (200 if is_guest else 401)


def test_signing_in_works_on_an_unlisted_host(guest_mode_client, monkeypatch):
    monkeypatch.setenv("LUMINARY_GUEST_HOSTS", "evolved")
    headers = {"x-forwarded-host": "my.example.com"}

    assert guest_mode_client.post("/api/auth/login", json={"password": ADMIN_PW}, headers=headers).status_code == 200
    assert guest_mode_client.get("/api/photos", headers=headers).status_code == 200
    assert guest_mode_client.post("/api/auth/logout", headers=headers).json()["authenticated"] is False


def test_guest_hosts_do_not_turn_guest_mode_on(login_required_client, monkeypatch):
    monkeypatch.setenv("LUMINARY_GUEST_HOSTS", "testserver")

    assert login_required_client.get("/api/photos").status_code == 401
