import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response

from .. import people, recognition
from ..models import FaceBox, FaceRefreshStatus, TagFaceRequest

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/faces/refresh", response_model=FaceRefreshStatus)
def refresh_faces(full: bool = False) -> dict:
    # full=False (default): the non-destructive scope (sync's
    # post-sync trigger; the Manage page's button for it was removed) -- only matches still-untagged faces against
    # people already manually tagged, same scope as sync.py's own
    # post-sync trigger, existing boxes/tags left completely alone.
    #
    # full=True: the management page's destructive "Full Face Refresh"
    # button (in its danger zone, alongside purge) -- re-detects every
    # photo's faces against the current detection settings first
    # (discarding every existing tag, manual or auto, along with the
    # stale boxes), then re-matches the whole library. See
    # recognition.py's module docstring ("two callers ask for different
    # scopes") for the full reasoning.
    return recognition.start_refresh(full=full)


@router.get("/faces/refresh/status", response_model=FaceRefreshStatus)
def get_refresh_status() -> dict:
    return recognition.progress.snapshot()


@router.post("/faces/{face_id}/tag", response_model=FaceBox)
def tag_face(face_id: str, body: TagFaceRequest, background_tasks: BackgroundTasks) -> dict:
    # The tag itself is a quick DB write; the crop (reads the original off
    # the photos backend) and the description rewrite (LLM + embeddings)
    # run after the response is sent.
    try:
        face = people.tag_face(face_id, body.person_id, defer_slow_work=True)
    except people.KindMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not face:
        raise HTTPException(status_code=404, detail="Face or individual not found")
    background_tasks.add_task(people.finish_tag, face_id, body.person_id)
    return face


@router.delete("/faces/{face_id}/tag", status_code=204)
def untag_face(face_id: str) -> None:
    if not people.untag_face(face_id):
        raise HTTPException(status_code=404, detail="Face not found")


@router.get("/faces/{face_id}/thumbnail")
def get_face_thumbnail(face_id: str) -> Response:
    thumbnail = people.get_face_thumbnail(face_id)
    if not thumbnail:
        raise HTTPException(status_code=404, detail="No thumbnail for this face (not tagged, or not found)")
    return Response(content=thumbnail, media_type="image/jpeg")
