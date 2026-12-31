import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response

from .. import people
from ..models import ConfirmFacesRequest, ConfirmFacesResponse, FaceBox, TagFaceRequest

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/faces/{face_id}/tag", response_model=FaceBox)
def tag_face(face_id: str, body: TagFaceRequest, background_tasks: BackgroundTasks) -> dict:
    # The tag itself is a quick DB write; the crop (reads the original off
    # the photos backend) runs after the response is sent. The description
    # is left to the worker's daily `descriptions` step.
    try:
        face = people.tag_face(face_id, body.person_id, defer_slow_work=True)
    except people.KindMismatch as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not face:
        raise HTTPException(status_code=404, detail="Face or individual not found")
    background_tasks.add_task(people.finish_tag, face_id, body.person_id)
    return face


@router.post("/faces/confirm", response_model=ConfirmFacesResponse)
def confirm_faces(body: ConfirmFacesRequest) -> dict:
    return {"face_ids": people.confirm_faces(body.person_id, body.face_ids)}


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
