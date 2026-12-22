from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response

from .. import auth, embeddings, notes, storage
from ..models import Note, NoteList, NotedPhotoIds, NoteRequest

router = APIRouter()


def _view(principal: auth.Principal, note: dict) -> dict:
    # author_subject stays server-side; the client only needs can_edit.
    return {**note, "can_edit": notes.can_change(principal, note)}


def _body(raw: str) -> str:
    text = raw.strip()
    if not text:
        raise HTTPException(status_code=422, detail="A note must not be empty")
    if len(text) > notes.MAX_LENGTH:
        raise HTTPException(status_code=422, detail=f"A note is limited to {notes.MAX_LENGTH} characters")
    return text


def _changeable(principal: auth.Principal, note_id: str) -> None:
    note = notes.get_note(note_id)
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    if not notes.can_change(principal, note):
        raise HTTPException(status_code=403, detail="You can only change your own notes")


@router.get("/notes/photos", response_model=NotedPhotoIds)
def get_noted_photos() -> dict:
    return {"photo_ids": notes.list_noted_photo_ids()}


@router.get("/photos/{photo_id}/notes", response_model=NoteList)
def get_notes(photo_id: str, request: Request) -> dict:
    principal = auth.current_principal(request)
    if not storage.get_photo(photo_id):
        raise HTTPException(status_code=404, detail="Photo not found")
    return {
        "notes": [_view(principal, note) for note in notes.list_notes(photo_id)],
        "can_add": notes.can_add(principal),
    }


@router.post("/photos/{photo_id}/notes", response_model=Note, status_code=201)
def create_note(photo_id: str, body: NoteRequest, request: Request, background: BackgroundTasks) -> dict:
    principal = auth.current_principal(request)
    if not notes.can_add(principal):
        raise HTTPException(status_code=403, detail="Sign in with your own account to add a note")
    if not storage.get_photo(photo_id):
        raise HTTPException(status_code=404, detail="Photo not found")
    note = notes.create_note(photo_id, principal, _body(body.body))
    # After the response: makes the note findable by meaning (chat search).
    background.add_task(embeddings.embed_note, note["id"])
    return _view(principal, note)


@router.patch("/notes/{note_id}", response_model=Note)
def update_note(note_id: str, body: NoteRequest, request: Request, background: BackgroundTasks) -> dict:
    principal = auth.current_principal(request)
    _changeable(principal, note_id)
    note = notes.update_note(note_id, _body(body.body))
    if not note:
        raise HTTPException(status_code=404, detail="Note not found")
    background.add_task(embeddings.embed_note, note_id)
    return _view(principal, note)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: str, request: Request) -> Response:
    _changeable(auth.current_principal(request), note_id)
    notes.delete_note(note_id)
    return Response(status_code=204)
