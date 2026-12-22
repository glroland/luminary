import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from .. import auth, oidc
from ..config import get_auth_enabled, get_auth_mode

logger = logging.getLogger(__name__)

router = APIRouter()

# URL scheme the iOS app listens on for the end of an SSO sign-in.
APP_SCHEME = "luminary"


class SessionInfo(BaseModel):
    auth_enabled: bool
    guest_mode: bool
    # Whether the caller may use the app at all right now (false: show the
    # login screen), and as what. `role` is null when not authenticated.
    authenticated: bool
    role: Optional[str] = None
    display_name: Optional[str] = None
    # How a visitor can sign in: "password" and/or "oidc" (empty when auth is off).
    methods: list[str] = []
    # A real sign-in (not an anonymous guest, nor auth switched off): what
    # the header shows a name and "Sign out" for.
    signed_in: bool = False


class LoginRequest(BaseModel):
    password: str


def _info(request: Request, principal: Optional[auth.Principal]) -> SessionInfo:
    return SessionInfo(
        auth_enabled=get_auth_enabled(),
        guest_mode=auth.guest_allowed(request),
        authenticated=principal is not None,
        role=principal.role if principal else None,
        display_name=(principal.display_name or None) if principal else None,
        signed_in=principal is not None and principal.provider not in ("anonymous", "disabled"),
        methods=[] if get_auth_mode() == "off" else [get_auth_mode()],
    )


@router.get("/auth/session", response_model=SessionInfo)
def get_session(request: Request) -> SessionInfo:
    return _info(request, auth.resolve_principal(request))


@router.post("/auth/login", response_model=SessionInfo)
def login(body: LoginRequest, request: Request, response: Response) -> SessionInfo:
    if not get_auth_enabled():
        return _info(request, auth.ADMIN_WHEN_DISABLED)
    if get_auth_mode() == "oidc":
        raise HTTPException(status_code=404, detail="Password sign-in is disabled; use single sign-on")
    retry_after = auth.login_retry_after()
    if retry_after:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    principal = auth.authenticate({"password": body.password})
    if principal is None:
        auth.record_login_failure()
        logger.warning("Failed sign-in attempt")
        raise HTTPException(status_code=401, detail="Invalid password")
    response.set_cookie(
        auth.SESSION_COOKIE,
        auth.create_session(principal),
        max_age=auth.session_max_age(),
        httponly=True,
        samesite="strict",
        secure=auth.cookie_secure(request),
        path=auth.cookie_path(request),
    )
    logger.info("Signed in as %s", principal.role)
    return _info(request, principal)


@router.post("/auth/logout", response_model=SessionInfo)
def logout(request: Request, response: Response) -> SessionInfo:
    response.delete_cookie(auth.SESSION_COOKIE, path=auth.cookie_path(request), httponly=True, samesite="strict")
    # What the caller is now: nobody, or an anonymous guest if those are allowed.
    if not get_auth_enabled():
        return _info(request, auth.ADMIN_WHEN_DISABLED)
    return _info(request, auth.ANONYMOUS_GUEST if auth.guest_allowed(request) else None)


# --- OpenID Connect (LUMINARY_AUTH_MODE=oidc) -------------------------------------


def _require_oidc() -> None:
    if get_auth_mode() != "oidc":
        raise HTTPException(status_code=404, detail="Single sign-on is not enabled")


def _error_page(request: Request, message: str, status: int) -> HTMLResponse:
    from html import escape

    body = (
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>Luminary sign-in</title>"
        '<body style="font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem">'
        f"<h1>Sign-in failed</h1><p>{escape(message)}</p>"
        f'<p><a href="{escape(oidc.app_home(request))}">Back to Luminary</a></p></body>'
    )
    response = HTMLResponse(body, status_code=status)
    response.delete_cookie(oidc.STATE_COOKIE, path=auth.cookie_path(request))
    return response


@router.get("/auth/oidc/login", include_in_schema=False)
def oidc_login(request: Request, return_to: Optional[str] = None, app_challenge: Optional[str] = None):
    return _start_sign_in(request, return_to, app_challenge=app_challenge)


@router.get("/auth/oidc/change-password", include_in_schema=False)
def oidc_change_password(request: Request, return_to: Optional[str] = None):
    """Send the user to Keycloak to set a new password, then back here.
    Luminary never sees the password."""
    return _start_sign_in(request, return_to, change_password=True)


def _start_sign_in(request: Request, return_to: Optional[str], **options):
    _require_oidc()
    try:
        url, state_cookie = oidc.begin(request, return_to, **options)
    except oidc.OidcError as exc:
        return _error_page(request, str(exc), exc.status)
    response = RedirectResponse(url, status_code=302)
    # Lax, not Strict: the callback is a cross-site navigation from the IdP,
    # which a Strict cookie would not accompany.
    response.set_cookie(
        oidc.STATE_COOKIE,
        state_cookie,
        max_age=oidc.STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure(request),
        path=auth.cookie_path(request),
    )
    return response


@router.get("/auth/oidc/callback", include_in_schema=False)
def oidc_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    kc_action_status: Optional[str] = None,
):
    _require_oidc()
    if error or not code or not state:
        logger.warning("OIDC callback without a code (error=%r)", error)
        return _error_page(request, "Sign-in was cancelled or refused.", 400)
    try:
        principal, return_to, app_challenge = oidc.complete_full(request, code, state)
    except oidc.OidcError as exc:
        return _error_page(request, str(exc), exc.status)
    if app_challenge:
        # The native app's web-auth session ends at this custom scheme; the
        # app redeems the code at /auth/oidc/app-session.
        response = RedirectResponse(f"{APP_SCHEME}://auth?code={oidc.app_code(principal, app_challenge)}", status_code=302)
        response.delete_cookie(oidc.STATE_COOKIE, path=auth.cookie_path(request))
        return response
    return_to = oidc.password_change_return(request, return_to, kc_action_status)
    response = RedirectResponse(return_to, status_code=302)
    response.delete_cookie(oidc.STATE_COOKIE, path=auth.cookie_path(request))
    response.set_cookie(
        auth.SESSION_COOKIE,
        auth.create_session(principal),
        max_age=auth.session_max_age(),
        httponly=True,
        samesite="strict",
        secure=auth.cookie_secure(request),
        path=auth.cookie_path(request),
    )
    return response


class AppSessionRequest(BaseModel):
    code: str
    verifier: str


@router.post("/auth/oidc/app-session", include_in_schema=False)
def oidc_app_session(body: AppSessionRequest, request: Request):
    """The iOS app's last SSO step: trade the callback's code plus the PKCE
    verifier for the usual session cookie."""
    _require_oidc()
    principal = oidc.redeem_app_code(body.code, body.verifier)
    if principal is None:
        raise HTTPException(status_code=400, detail="The sign-in code is invalid or expired.")
    response = Response(status_code=204)
    response.set_cookie(
        auth.SESSION_COOKIE,
        auth.create_session(principal),
        max_age=auth.session_max_age(),
        httponly=True,
        samesite="strict",
        secure=auth.cookie_secure(request),
        path=auth.cookie_path(request),
    )
    return response


@router.get("/auth/oidc/logout", include_in_schema=False)
def oidc_logout(request: Request):
    """Clear the Luminary session and end the user's Keycloak session too."""
    _require_oidc()
    target = oidc.logout_url(request) or oidc.app_home(request)
    response = RedirectResponse(target, status_code=302)
    response.delete_cookie(auth.SESSION_COOKIE, path=auth.cookie_path(request), httponly=True, samesite="strict")
    return response
