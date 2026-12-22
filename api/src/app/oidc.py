"""OpenID Connect sign-in (Keycloak), used when LUMINARY_AUTH_MODE=oidc.

Authorization-code flow with PKCE, run entirely server-side: the browser is
redirected to the IdP and back, and never holds a token. The callback
validates the ID token, maps the user's groups to a role and then issues the
same signed session cookie the password login does (provider "oidc"), so
nothing downstream of auth.py knows the difference. See docs/security.md.

Everything that can fail raises `OidcError`; the router turns it into a
plain page. Messages are safe to show, details go to the log.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from . import auth
from .config import (
    get_oidc_client_id,
    get_oidc_client_secret,
    get_oidc_group,
    get_oidc_groups_claim,
    get_oidc_issuer,
    get_oidc_scopes,
    get_public_url,
)

logger = logging.getLogger(__name__)

STATE_COOKIE = "luminary_oidc"
STATE_TTL_SECONDS = 600
HTTP_TIMEOUT = 10.0
DISCOVERY_TTL_SECONDS = 3600
_ALGORITHMS = ("RS256", "RS384", "RS512", "ES256", "ES384", "PS256")
_RETURN_TO_RE = re.compile(r"^/(?![/\\])[^\x00-\x1f\\]*$")
_ROLES = (auth.ADMIN, auth.EDITOR, auth.GUEST)  # highest first


class OidcError(Exception):
    """A sign-in failure. `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# --- discovery -------------------------------------------------------------------

_lock = threading.Lock()
_discovery: dict = {}  # {"issuer": str, "at": float, "doc": dict, "jwks": PyJWKClient}


def reset() -> None:
    with _lock:
        _discovery.clear()


def _http_get_json(url: str) -> dict:
    response = httpx.get(url, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    return response.json()


def discover() -> dict:
    """The issuer's discovery document, cached for an hour (and per issuer)."""
    issuer = get_oidc_issuer()
    with _lock:
        if _discovery.get("issuer") == issuer and time.time() - _discovery["at"] < DISCOVERY_TTL_SECONDS:
            return _discovery["doc"]
    try:
        doc = _http_get_json(f"{issuer}/.well-known/openid-configuration")
    except (httpx.HTTPError, ValueError) as exc:
        logger.error("OIDC discovery failed for %s: %s", issuer, exc)
        raise OidcError("The sign-in service is unavailable. Try again shortly.", 502)
    if doc.get("issuer") != issuer:
        logger.error("OIDC discovery issuer mismatch: configured %s, document says %s", issuer, doc.get("issuer"))
        raise OidcError("The sign-in service is misconfigured.", 502)
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not doc.get(key):
            logger.error("OIDC discovery document has no %s", key)
            raise OidcError("The sign-in service is misconfigured.", 502)
    import jwt

    with _lock:
        _discovery.update(issuer=issuer, at=time.time(), doc=doc, jwks=jwt.PyJWKClient(doc["jwks_uri"], timeout=HTTP_TIMEOUT))
    return doc


# --- URLs ------------------------------------------------------------------------


def safe_return_to(value: Optional[str], default: str) -> str:
    """A same-origin path to land on after sign-in; anything else (another
    host, a scheme, `//evil`, backslashes, control characters) is replaced by
    `default`, so the login route can't be used as an open redirect."""
    return value if value and _RETURN_TO_RE.match(value) else default


def public_base(request) -> str:
    """Scheme, host and mount prefix the browser sees, without a trailing slash."""
    configured = get_public_url()
    if configured:
        return configured
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto not in ("http", "https"):
        proto = request.url.scheme
    hosts = auth.external_hosts(request)
    host = hosts[0] if hosts else ""
    if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d{1,5})?", host):
        raise OidcError("Could not work out the public address of this site.", 400)
    prefix = auth.cookie_path(request)
    return f"{proto}://{host}{'' if prefix == '/' else prefix}"


def redirect_uri(request) -> str:
    return f"{public_base(request)}/api/auth/oidc/callback"


def app_home(request) -> str:
    """Path of the app's front page as the browser sees it."""
    prefix = auth.cookie_path(request)
    return "/" if prefix == "/" else f"{prefix}/"


# --- the flow's own state cookie (signed, short-lived) ---------------------------


def _seal(body: dict) -> str:
    payload = auth._b64(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    return f"{payload}.{auth._sign(payload, auth.get_session_secret())}"


def _open(token: Optional[str], now: Optional[float] = None) -> Optional[dict]:
    secret = auth.get_session_secret()
    if not token or not secret or token.count(".") != 1:
        return None
    payload, signature = token.split(".")
    try:
        if not hmac.compare_digest(signature, auth._sign(payload, secret)):
            return None
        body = json.loads(auth._unb64(payload))
    except (ValueError, TypeError):
        return None
    if not isinstance(body, dict) or body.get("exp", 0) <= (now if now is not None else time.time()):
        return None
    return body


# --- steps -----------------------------------------------------------------------


APP_CODE_TTL_SECONDS = 60
_APP_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")


def begin(
    request, return_to: Optional[str], app_challenge: Optional[str] = None, change_password: bool = False
) -> tuple[str, str]:
    """Start a sign-in. Returns (IdP URL to redirect to, state cookie value).

    `app_challenge` (base64url SHA-256, 43 chars) marks a native-app sign-in:
    the callback then hands a short-lived code back to the app instead of
    setting the cookie, see `app_code`/`redeem_app_code`.

    `change_password` asks Keycloak to have the user set a new password on the
    way (an application-initiated action); it then returns as a normal sign-in."""
    if app_challenge is not None and not _APP_CHALLENGE_RE.match(app_challenge):
        raise OidcError("Invalid app sign-in request.", 400)
    doc = discover()
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    cookie = _seal(
        {
            "state": state,
            "nonce": nonce,
            "verifier": verifier,
            "return_to": safe_return_to(return_to, app_home(request)),
            **({"app_challenge": app_challenge} if app_challenge else {}),
            **({"change_password": True} if change_password else {}),
            "exp": int(time.time()) + STATE_TTL_SECONDS,
        }
    )
    query = urlencode(
        {
            **({"kc_action": "UPDATE_PASSWORD"} if change_password else {}),
            "response_type": "code",
            "client_id": get_oidc_client_id(),
            "redirect_uri": redirect_uri(request),
            "scope": get_oidc_scopes(),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{doc['authorization_endpoint']}?{query}", cookie


def _exchange_code(doc: dict, code: str, verifier: str, redirect: str) -> dict:
    try:
        response = httpx.post(
            doc["token_endpoint"],
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect, "code_verifier": verifier},
            auth=(get_oidc_client_id(), get_oidc_client_secret()),
            timeout=HTTP_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        logger.error("OIDC token request failed: %s", exc)
        raise OidcError("The sign-in service is unavailable. Try again shortly.", 502)
    if response.status_code != 200:
        logger.warning("OIDC token endpoint answered %s: %s", response.status_code, response.text[:300])
        raise OidcError("Sign-in was refused by the sign-in service.", 400)
    try:
        return response.json()
    except ValueError:
        raise OidcError("The sign-in service sent an unreadable answer.", 502)


def _validate_id_token(doc: dict, id_token: str, nonce: str) -> dict:
    import jwt

    allowed = [a for a in doc.get("id_token_signing_alg_values_supported", _ALGORITHMS) if a in _ALGORITHMS]
    try:
        key = _discovery["jwks"].get_signing_key_from_jwt(id_token).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=allowed or list(_ALGORITHMS),
            audience=get_oidc_client_id(),
            issuer=get_oidc_issuer(),
            leeway=30,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except (jwt.PyJWTError, KeyError) as exc:
        logger.warning("OIDC ID token rejected: %s", exc)
        raise OidcError("Sign-in could not be verified.", 400)
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        logger.warning("OIDC ID token nonce mismatch")
        raise OidcError("Sign-in could not be verified.", 400)
    audience = claims["aud"]
    if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != get_oidc_client_id():
        logger.warning("OIDC ID token azp %r is not this client", claims.get("azp"))
        raise OidcError("Sign-in could not be verified.", 400)
    return claims


def role_for(claims: dict) -> Optional[str]:
    """The highest role the user's groups grant, or None for no access."""
    groups = claims.get(get_oidc_groups_claim())
    if isinstance(groups, str):
        groups = [groups]
    if not isinstance(groups, list):
        return None
    held = {g for g in groups if isinstance(g, str)}
    for role in _ROLES:
        if get_oidc_group(role) in held:
            return role
    return None


def app_code(principal: auth.Principal, challenge: str) -> str:
    """A sealed, 60-second code carrying the signed-in principal, bound to the
    app's PKCE challenge. It holds no session, so an app that intercepts the
    custom-scheme redirect can't use it without the verifier."""
    return _seal(
        {
            "sub": principal.subject,
            "role": principal.role,
            "name": principal.display_name,
            "challenge": challenge,
            "exp": int(time.time()) + APP_CODE_TTL_SECONDS,
        }
    )


def redeem_app_code(code: str, verifier: str) -> Optional[auth.Principal]:
    body = _open(code)
    if body is None or "challenge" not in body:
        return None
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("utf-8")).digest()).rstrip(b"=").decode("ascii")
    if not hmac.compare_digest(str(body["challenge"]), digest):
        return None
    if body.get("role") not in ("guest", "editor", "admin") or not body.get("sub"):
        return None
    return auth.Principal(subject=str(body["sub"]), role=body["role"], provider="oidc", display_name=str(body.get("name", "")))


def password_change_return(request, return_to: str, status: Optional[str]) -> str:
    """`return_to` with the outcome of a password change added for the web app
    to report: `?password=updated|failed`. Unchanged for any other sign-in and
    for a cancelled change. `status` is Keycloak's `kc_action_status`."""
    saved = _open(request.cookies.get(STATE_COOKIE))
    outcome = {"success": "updated", "error": "failed"}.get(status or "")
    if not outcome or not saved or not saved.get("change_password"):
        return return_to
    parts = urlsplit(return_to)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "password"]
    return urlunsplit(parts._replace(query=urlencode(query + [("password", outcome)])))


def complete(request, code: str, state: str) -> tuple[auth.Principal, str]:
    """Finish a sign-in from the callback. Returns (principal, return_to)."""
    return complete_full(request, code, state)[:2]


def complete_full(request, code: str, state: str) -> tuple[auth.Principal, str, Optional[str]]:
    """Like `complete`, plus the app's PKCE challenge when the sign-in was started by the app."""
    saved = _open(request.cookies.get(STATE_COOKIE))
    if saved is None:
        raise OidcError("The sign-in attempt expired. Start again.", 400)
    if not hmac.compare_digest(str(saved.get("state", "")), state or ""):
        logger.warning("OIDC callback state mismatch")
        raise OidcError("The sign-in attempt could not be verified. Start again.", 400)
    doc = discover()
    tokens = _exchange_code(doc, code, saved["verifier"], redirect_uri(request))
    id_token = tokens.get("id_token")
    if not isinstance(id_token, str):
        raise OidcError("The sign-in service did not return an identity.", 502)
    claims = _validate_id_token(doc, id_token, saved["nonce"])
    role = role_for(claims)
    name = str(claims.get("name") or claims.get("preferred_username") or claims.get("email") or claims["sub"])
    if role is None:
        claim = get_oidc_groups_claim()
        logger.warning(
            "OIDC user %s is in none of the Luminary groups; refused. Token claim %r: %s; expected one of %s. "
            "Other claims in the token: %s",
            claims.get("preferred_username") or claims["sub"],
            claim,
            repr(claims[claim])[:300] if claim in claims else "MISSING from the ID token (check the Group Membership mapper: "
            "claim name, Add to ID token)",
            [get_oidc_group(r) for r in _ROLES],
            sorted(k for k in claims if k not in ("exp", "iat", "auth_time", "jti", "nonce", "sid", "at_hash", "acr")),
        )
        raise OidcError("Your account is not authorised to use Luminary. Ask an administrator to add you to a Luminary group.", 403)
    logger.info("OIDC sign-in: %s as %s", claims.get("preferred_username") or claims["sub"], role)
    principal = auth.Principal(subject=str(claims["sub"]), role=role, provider="oidc", display_name=name)
    return principal, saved["return_to"], saved.get("app_challenge")


def logout_url(request) -> Optional[str]:
    """The IdP's end-session URL (RP-initiated logout) returning to the app, or None."""
    try:
        endpoint = discover().get("end_session_endpoint")
    except OidcError:
        return None
    if not endpoint:
        return None
    return f"{endpoint}?" + urlencode(
        {"client_id": get_oidc_client_id(), "post_logout_redirect_uri": f"{public_base(request)}/"}
    )
