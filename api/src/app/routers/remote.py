"""Token-authenticated access for remote displays (the phone/tablet apps).

`GET /api/remote/album/image` takes an album token (``Authorization: Bearer
<token>`` -- never a query parameter, which would end up in access logs) and
answers with one random still image from that album as raw image bytes, plus
how long to show it. Each call is independent: the server keeps no per-device
state, so a client that doesn't want the same image twice in a row passes the
last ``X-Luminary-Photo-Id`` back as ``?exclude=``.

The route is ``PUBLIC`` in ``auth.ROUTE_POLICY`` (no session), so this module
does the checking itself. A token never becomes an ``auth.Principal`` and
opens nothing but this one route. Read-only against the photos backend.
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, Response

from .. import albums, auth, storage

logger = logging.getLogger(__name__)

router = APIRouter()

DISPLAY_SECONDS_HEADER = "X-Luminary-Display-Seconds"
PHOTO_ID_HEADER = "X-Luminary-Photo-Id"
TRANSITION_HEADER = "X-Luminary-Transition"
# Keeps a client from asking for a huge or absurdly tiny rendering.
MIN_MAX_DIMENSION = 64
MAX_MAX_DIMENSION = 8192


def _bearer(request: Request) -> Optional[str]:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" and value.strip() else None


def _header(description: str, **schema) -> dict:
    return {"description": description, "schema": schema}


_ALBUM_HEADERS = {
    DISPLAY_SECONDS_HEADER: _header("How long to show the image, or to wait before asking again", type="integer"),
    TRANSITION_HEADER: _header("How to change to this image", type="string", enum=list(albums.TRANSITIONS)),
}


# Clients of this route are hard to update: its contract is frozen in
# docs/slideshow-openapi.json (see export_openapi.py).
@router.get(
    "/remote/album/image",
    response_class=Response,
    responses={
        200: {
            "content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}},
            "headers": {**_ALBUM_HEADERS, PHOTO_ID_HEADER: _header("The image's id, for ?exclude=", type="string")},
            "description": "One random image",
        },
        204: {"headers": _ALBUM_HEADERS, "description": "The album has no images right now; ask again later"},
        401: {"description": "Missing or unknown token"},
        429: {
            "headers": {"Retry-After": _header("Seconds to wait", type="integer")},
            "description": "Too many bad tokens",
        },
        502: {"description": "The image could not be read from the photos backend"},
    },
)
def get_remote_album_image(
    request: Request,
    exclude: Optional[str] = Query(default=None, description="Photo id to avoid (the one just shown)"),
    max_dimension: Optional[int] = Query(
        default=None, ge=MIN_MAX_DIMENSION, le=MAX_MAX_DIMENSION, description="Cap the longest side, in pixels"
    ),
    max_width: Optional[int] = Query(
        default=None, ge=MIN_MAX_DIMENSION, le=MAX_MAX_DIMENSION, description="Cap the width, in pixels"
    ),
    max_height: Optional[int] = Query(
        default=None, ge=MIN_MAX_DIMENSION, le=MAX_MAX_DIMENSION, description="Cap the height, in pixels"
    ),
) -> Response:
    retry_after = auth.token_retry_after()
    if retry_after:
        raise HTTPException(
            status_code=429, detail="Too many attempts", headers={"Retry-After": str(retry_after)}
        )
    token = _bearer(request)
    album = albums.album_for_token(token) if token else None
    if album is None:
        auth.record_token_failure()
        raise HTTPException(status_code=401, detail="Invalid token", headers={"WWW-Authenticate": "Bearer"})

    headers = {
        DISPLAY_SECONDS_HEADER: str(album["rotation_minutes"] * 60),
        TRANSITION_HEADER: album["transition"],
        "Cache-Control": "no-store",
        # Lets a browser-based client read the custom headers.
        "Access-Control-Expose-Headers": f"{DISPLAY_SECONDS_HEADER}, {PHOTO_ID_HEADER}, {TRANSITION_HEADER}",
    }
    photo_id = albums.random_image_id(album, exclude)
    if photo_id is None:
        return Response(status_code=204, headers=headers)

    photo = storage.get_photo(photo_id)
    if not photo:  # deleted between the two queries
        return Response(status_code=204, headers=headers)
    try:
        rendered = storage.render_for_display(photo, max_dimension, max_width, max_height)
    except Exception:
        logger.exception("Failed to read photo %s (%s) for a remote display", photo_id, photo["filename"])
        raise HTTPException(status_code=502, detail="Could not read the image from the photos backend")
    if rendered is None:
        return Response(status_code=204, headers=headers)
    body, content_type = rendered
    headers[PHOTO_ID_HEADER] = photo_id
    return Response(body, media_type=content_type, headers=headers)
