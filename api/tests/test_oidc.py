"""OIDC sign-in against a fake IdP. No database: a tiny app carrying only the
auth router, with oidc's two HTTP calls and its key lookup replaced."""

import time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth, oidc
from app.routers import auth as auth_router

ISSUER = "https://sso.test/realms/home"
CLIENT = "luminary"
PUBLIC = "https://pub.test/luminary"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
DOC = {
    "issuer": ISSUER,
    "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
    "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
    "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
    "end_session_endpoint": f"{ISSUER}/protocol/openid-connect/logout",
    "id_token_signing_alg_values_supported": ["RS256"],
}


class FakeJwks:
    def __init__(self, key):
        self.key = key

    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": self.key.public_key()})()


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = str(self._body)

    def json(self):
        return self._body


@pytest.fixture
def idp(monkeypatch):
    for name in ("LUMINARY_AUTH_ENABLED", "LUMINARY_PUBLIC_URL", "LUMINARY_OIDC_ADMIN_GROUP",
                 "LUMINARY_OIDC_EDITOR_GROUP", "LUMINARY_OIDC_GUEST_GROUP", "LUMINARY_OIDC_GROUPS_CLAIM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "oidc")
    monkeypatch.setenv("LUMINARY_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("LUMINARY_OIDC_CLIENT_ID", CLIENT)
    monkeypatch.setenv("LUMINARY_OIDC_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("LUMINARY_SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("LUMINARY_PUBLIC_URL", PUBLIC)
    oidc.reset()
    monkeypatch.setattr(oidc, "_http_get_json", lambda url: dict(DOC))
    state = {"claims": {}, "key": KEY, "status": 200, "posted": None}

    def post(url, data=None, auth=None, timeout=None):
        state["posted"] = {"url": url, "data": data, "auth": auth}
        if state["status"] != 200:
            return FakeResponse(state["status"], {"error": "invalid_grant"})
        claims = {"iss": ISSUER, "aud": CLIENT, "sub": "u-1", "iat": int(time.time()), "exp": int(time.time()) + 300,
                  "nonce": state["nonce"], "preferred_username": "lee", "groups": ["/luminary-editors"], **state["claims"]}
        claims = {k: v for k, v in claims.items() if v is not None}
        return FakeResponse(200, {"id_token": jwt.encode(claims, state["key"], algorithm="RS256")})

    monkeypatch.setattr(oidc.httpx, "post", post)
    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api")
    client = TestClient(app, follow_redirects=False)
    state["client"] = client
    oidc.discover()
    oidc._discovery["jwks"] = FakeJwks(KEY)
    return state


def _start(idp, return_to=None):
    response = idp["client"].get("/api/auth/oidc/login", params={"return_to": return_to} if return_to else None)
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    idp["nonce"] = query["nonce"][0]
    return response, query


def _finish(idp, state=None, **kw):
    _, query = _start(idp, **kw)
    return idp["client"].get("/api/auth/oidc/callback", params={"code": "c0de", "state": state or query["state"][0]})


def test_login_redirects_to_the_idp_with_pkce_and_the_public_callback(idp):
    response, query = _start(idp)
    assert response.headers["location"].startswith(DOC["authorization_endpoint"])
    assert query["redirect_uri"] == [f"{PUBLIC}/api/auth/oidc/callback"]
    assert query["client_id"] == [CLIENT] and query["code_challenge_method"] == ["S256"]
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


def test_callback_signs_in_with_the_highest_group_role(idp):
    idp["claims"] = {"groups": ["/luminary-guests", "/luminary-admins", "/other"], "name": "Lee R"}
    response = _finish(idp)
    assert response.status_code == 302 and response.headers["location"] == "/"
    session = idp["client"].cookies.get(auth.SESSION_COOKIE)
    principal = auth.read_session(session)
    assert (principal.role, principal.provider, principal.subject, principal.display_name) == ("admin", "oidc", "u-1", "Lee R")
    assert idp["posted"]["data"]["code_verifier"] and idp["posted"]["auth"] == (CLIENT, "s3cret")


def test_return_to_is_kept_only_when_it_is_a_local_path(idp):
    assert _finish(idp, return_to="/display").headers["location"] == "/display"
    for bad in ("https://evil.test/", "//evil.test", "/\\evil.test", "javascript:alert(1)"):
        assert _finish(idp, return_to=bad).headers["location"] == "/", bad


def test_a_user_in_no_luminary_group_is_refused(idp):
    idp["claims"] = {"groups": ["/something-else"]}
    response = _finish(idp)
    assert response.status_code == 403 and auth.SESSION_COOKIE not in idp["client"].cookies


@pytest.mark.parametrize(
    "claims",
    [{"nonce": "wrong"}, {"aud": "someone-else"}, {"iss": "https://evil.test"}, {"exp": int(time.time()) - 3600},
     {"aud": [CLIENT, "other"], "azp": "other"}],
)
def test_a_bad_id_token_is_refused(idp, claims):
    idp["claims"] = claims
    response = _finish(idp)
    assert response.status_code == 400 and auth.SESSION_COOKIE not in idp["client"].cookies


def test_a_token_signed_by_another_key_is_refused(idp, monkeypatch):
    idp["key"] = OTHER_KEY  # IdP signs with a key the JWKS does not publish
    assert _finish(idp).status_code == 400


def test_state_mismatch_and_missing_state_cookie_are_refused(idp):
    assert _finish(idp, state="forged").status_code == 400
    idp["client"].cookies.clear()
    response = idp["client"].get("/api/auth/oidc/callback", params={"code": "c", "state": "s"})
    assert response.status_code == 400


def test_idp_error_or_refused_code(idp):
    _start(idp)
    assert idp["client"].get("/api/auth/oidc/callback", params={"error": "access_denied"}).status_code == 400
    idp["status"] = 400
    assert _finish(idp).status_code == 400


def test_password_login_is_disabled_and_session_lists_oidc(idp):
    assert idp["client"].post("/api/auth/login", json={"password": "x"}).status_code == 404


def test_logout_goes_through_the_idp_and_clears_the_session(idp):
    response = idp["client"].get("/api/auth/oidc/logout")
    assert response.status_code == 302
    assert response.headers["location"].startswith(DOC["end_session_endpoint"])
    assert "post_logout_redirect_uri=https%3A%2F%2Fpub.test%2Fluminary%2F" in response.headers["location"]


def _change_password(idp, status, return_to="/luminary/?a=1"):
    response = idp["client"].get("/api/auth/oidc/change-password", params={"return_to": return_to})
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["kc_action"] == ["UPDATE_PASSWORD"] and query["code_challenge_method"] == ["S256"]
    idp["nonce"] = query["nonce"][0]
    params = {"code": "c0de", "state": query["state"][0], "kc_action_status": status}
    return idp["client"].get("/api/auth/oidc/callback", params=params)


@pytest.mark.parametrize(
    "status, location",
    [("success", "/luminary/?a=1&password=updated"), ("error", "/luminary/?a=1&password=failed"),
     ("cancelled", "/luminary/?a=1")],
)
def test_change_password_goes_to_keycloak_and_reports_back(idp, status, location):
    response = _change_password(idp, status)
    assert response.headers["location"] == location
    assert auth.read_session(idp["client"].cookies.get(auth.SESSION_COOKIE)).subject == "u-1"


def test_a_plain_sign_in_neither_asks_for_nor_reports_a_password_change(idp):
    _, query = _start(idp)
    assert "kc_action" not in query
    params = {"code": "c0de", "state": query["state"][0], "kc_action_status": "success"}
    assert idp["client"].get("/api/auth/oidc/callback", params=params).headers["location"] == "/"


def test_sso_routes_are_404_outside_oidc_mode(idp, monkeypatch):
    monkeypatch.setenv("LUMINARY_AUTH_MODE", "off")
    assert idp["client"].get("/api/auth/oidc/login").status_code == 404
    assert idp["client"].get("/api/auth/oidc/change-password").status_code == 404


def test_redirect_uri_is_derived_from_forwarded_headers_when_no_public_url(idp, monkeypatch):
    monkeypatch.delenv("LUMINARY_PUBLIC_URL")
    response = idp["client"].get(
        "/api/auth/oidc/login",
        headers={"X-Forwarded-Host": "evolved.home.glroland.com", "X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/luminary"},
    )
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"] == ["https://evolved.home.glroland.com/luminary/api/auth/oidc/callback"]
    assert "path=/luminary" in response.headers["set-cookie"].lower()
    bad = idp["client"].get("/api/auth/oidc/login", headers={"X-Forwarded-Host": "evil.test/x?y"})
    assert bad.status_code == 400


def test_redirect_uri_prefers_the_edge_proxys_host_header(idp, monkeypatch):
    monkeypatch.delenv("LUMINARY_PUBLIC_URL")
    response = idp["client"].get(
        "/api/auth/oidc/login",
        headers={
            "X-Luminary-Host": "my.example.com:24348",
            "X-Forwarded-Host": "luminary.internal.example.com",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Prefix": "/luminary",
        },
    )
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["redirect_uri"] == ["https://my.example.com:24348/luminary/api/auth/oidc/callback"]


def test_session_reports_methods_and_whether_a_real_user_is_signed_in(idp, monkeypatch):
    monkeypatch.setenv("LUMINARY_GUEST_MODE_ENABLED", "true")
    anonymous = idp["client"].get("/api/auth/session").json()
    assert anonymous["methods"] == ["oidc"] and anonymous["signed_in"] is False and anonymous["role"] == "guest"
    _finish(idp)
    signed_in = idp["client"].get("/api/auth/session").json()
    assert signed_in["signed_in"] is True and signed_in["role"] == "editor" and signed_in["display_name"] == "lee"


def test_refusal_logs_what_the_groups_claim_held(idp, caplog):
    idp["claims"] = {"groups": ["luminary-admins"]}  # no leading slash: "Full group path" was off
    with caplog.at_level("WARNING", logger="app.oidc"):
        assert _finish(idp).status_code == 403
    assert "'luminary-admins'" in caplog.text and "/luminary-admins" in caplog.text
    caplog.clear()
    idp["claims"] = {"groups": None}
    with caplog.at_level("WARNING", logger="app.oidc"):
        assert _finish(idp).status_code == 403
    assert "MISSING" in caplog.text


def _app_challenge(verifier):
    import base64
    import hashlib

    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _app_sign_in(idp, verifier="v" * 64):
    response = idp["client"].get("/api/auth/oidc/login", params={"app_challenge": _app_challenge(verifier)})
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    idp["nonce"] = query["nonce"][0]
    return idp["client"].get("/api/auth/oidc/callback", params={"code": "c0de", "state": query["state"][0]})


def test_app_sign_in_returns_a_code_and_the_verifier_redeems_it_for_the_cookie(idp):
    idp["claims"] = {"groups": ["/luminary-editors"], "name": "Lee R"}
    response = _app_sign_in(idp)
    location = response.headers["location"]
    assert location.startswith("luminary://auth?code=")
    assert auth.SESSION_COOKIE not in response.headers.get("set-cookie", "")
    code = parse_qs(urlparse(location).query)["code"][0]
    redeemed = idp["client"].post("/api/auth/oidc/app-session", json={"code": code, "verifier": "v" * 64})
    assert redeemed.status_code == 204
    principal = auth.read_session(redeemed.cookies.get(auth.SESSION_COOKIE))
    assert (principal.role, principal.provider, principal.display_name) == ("editor", "oidc", "Lee R")


def test_app_code_needs_the_matching_verifier_and_expires(idp, monkeypatch):
    code = parse_qs(urlparse(_app_sign_in(idp).headers["location"]).query)["code"][0]
    post = lambda c, v: idp["client"].post("/api/auth/oidc/app-session", json={"code": c, "verifier": v}).status_code
    assert post(code, "w" * 64) == 400
    assert post(code[:-2] + "xx", "v" * 64) == 400
    real = time.time()
    monkeypatch.setattr(oidc.time, "time", lambda: real + oidc.APP_CODE_TTL_SECONDS + 5)
    assert post(code, "v" * 64) == 400


def test_app_sign_in_rejects_a_malformed_challenge(idp):
    response = idp["client"].get("/api/auth/oidc/login", params={"app_challenge": "short"})
    assert response.status_code == 400
