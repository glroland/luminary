import logging

import psycopg
from fastapi import APIRouter, HTTPException

from .. import albums
from ..models import (
    Album,
    AlbumList,
    AlbumPhotoIds,
    AlbumPhotosRequest,
    CreateAlbumRequest,
    UpdateAlbumRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _name(raw: str) -> str:
    name = raw.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Name must not be empty")
    return name


@router.get("/albums", response_model=AlbumList)
def get_albums() -> dict:
    return {"albums": albums.list_albums()}


@router.post("/albums", response_model=Album, status_code=201)
def create_album(body: CreateAlbumRequest) -> dict:
    name = _name(body.name)
    try:
        return albums.create_album(
            name,
            body.date_from,
            body.date_to,
            body.tag_match,
            body.individual_match,
            body.tag_ids,
            body.individual_ids,
        )
    except albums.AlbumInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail=f"An album named {name!r} already exists")


@router.get("/albums/{album_id}", response_model=Album)
def get_album(album_id: str) -> dict:
    album = albums.get_album(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    return album


@router.patch("/albums/{album_id}", response_model=Album)
def update_album(album_id: str, body: UpdateAlbumRequest) -> dict:
    fields = {key: getattr(body, key) for key in body.model_fields_set}
    if "name" in fields:
        fields["name"] = _name(fields["name"] or "")
    for key in ("tag_match", "individual_match"):
        if key in fields and fields[key] is None:
            del fields[key]
    try:
        album = albums.update_album(album_id, **fields)
    except albums.AlbumInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except psycopg.errors.UniqueViolation:
        raise HTTPException(status_code=409, detail="An album with that name already exists")
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    return album


@router.delete("/albums/{album_id}", status_code=204)
def delete_album(album_id: str) -> None:
    if not albums.delete_album(album_id):
        raise HTTPException(status_code=404, detail="Album not found")


@router.get("/albums/{album_id}/photos", response_model=AlbumPhotoIds)
def get_album_photo_ids(album_id: str) -> dict:
    """Computed when asked: the album's current photo ids, newest first."""
    photo_ids = albums.list_photo_ids(album_id)
    if photo_ids is None:
        raise HTTPException(status_code=404, detail="Album not found")
    return {"photo_ids": photo_ids}


@router.get("/albums/{album_id}/manual-photos", response_model=AlbumPhotoIds)
def get_album_manual_photo_ids(album_id: str) -> dict:
    """Photos added by hand (what the Albums page lets an editor remove)."""
    photo_ids = albums.list_manual_photo_ids(album_id)
    if photo_ids is None:
        raise HTTPException(status_code=404, detail="Album not found")
    return {"photo_ids": photo_ids}


@router.post("/albums/{album_id}/photos/add", response_model=Album)
def add_album_photos(album_id: str, body: AlbumPhotosRequest) -> dict:
    album = albums.add_photos(album_id, body.photo_ids)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    return album


@router.post("/albums/{album_id}/photos/remove", response_model=Album)
def remove_album_photos(album_id: str, body: AlbumPhotosRequest) -> dict:
    album = albums.remove_photos(album_id, body.photo_ids)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    return album
