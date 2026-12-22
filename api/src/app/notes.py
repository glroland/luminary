"""Notes people write about a photo. Postgres only.

Anyone signed in as themselves may add one: an SSO user of any role, or an
editor or admin. An anonymous guest or the shared guest password can't be told
apart from the next one, so they only read. A note's author may change or
delete it; editors and admins may change any note.
"""

import uuid
from typing import Optional

from .auth import Principal
from .database import get_connection

MAX_LENGTH = 4000

_COLUMNS = "id, photo_id, author_subject, author_name, body, created_at, updated_at"


def can_add(principal: Principal) -> bool:
    return principal.is_editor or principal.provider == "oidc"


def can_change(principal: Principal, note: dict) -> bool:
    if principal.is_editor:
        return True
    return principal.provider == "oidc" and note["author_subject"] == principal.subject


def list_notes(photo_id: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM photo_notes WHERE photo_id = %s ORDER BY created_at, id", (photo_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def list_noted_photo_ids() -> list[str]:
    with get_connection() as conn:
        rows = conn.execute("SELECT DISTINCT photo_id FROM photo_notes").fetchall()
    return [row["photo_id"] for row in rows]


def get_note(note_id: str) -> Optional[dict]:
    with get_connection() as conn:
        row = conn.execute(f"SELECT {_COLUMNS} FROM photo_notes WHERE id = %s", (note_id,)).fetchone()
    return dict(row) if row else None


def create_note(photo_id: str, principal: Principal, body: str) -> dict:
    with get_connection() as conn:
        row = conn.execute(
            "INSERT INTO photo_notes (id, photo_id, author_subject, author_name, body) "
            f"VALUES (%s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
            (str(uuid.uuid4()), photo_id, principal.subject, principal.display_name, body),
        ).fetchone()
        conn.commit()
    return dict(row)


def update_note(note_id: str, body: str) -> Optional[dict]:
    with get_connection() as conn:
        row = conn.execute(
            f"UPDATE photo_notes SET body = %s, updated_at = now() WHERE id = %s RETURNING {_COLUMNS}",
            (body, note_id),
        ).fetchone()
        # Drop the old text's vectors now; the new ones follow (embeddings.embed_note).
        conn.execute("DELETE FROM photo_embeddings WHERE source_id = %s", (note_id,))
        conn.commit()
    return dict(row) if row else None


def delete_note(note_id: str) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM photo_notes WHERE id = %s", (note_id,))
        conn.execute("DELETE FROM photo_embeddings WHERE source_id = %s", (note_id,))
        conn.commit()


def bodies_for_photos(photo_ids: list[str]) -> dict[str, list[str]]:
    """Note texts by photo id, for search ranking."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT photo_id, body FROM photo_notes WHERE photo_id = ANY(%s) ORDER BY created_at", (photo_ids,)
        ).fetchall()
    found: dict[str, list[str]] = {}
    for row in rows:
        found.setdefault(row["photo_id"], []).append(row["body"])
    return found


def find_notes(
    author: Optional[str] = None,
    photo_id: Optional[str] = None,
    filename: Optional[str] = None,
    photo_ids: Optional[list[str]] = None,
) -> list[dict]:
    """Notes with their photo's filename, newest first. `author` and `filename`
    match any part, case-insensitively; `photo_ids` restricts to those photos."""
    where, params = ["TRUE"], []
    for column, text in (("n.author_name", author), ("p.filename", filename)):
        if text:
            where.append(f"strpos(lower({column}), lower(%s)) > 0")
            params.append(text)
    if photo_id:
        where.append("n.photo_id = %s")
        params.append(photo_id)
    if photo_ids is not None:
        where.append("n.photo_id = ANY(%s)")
        params.append(photo_ids)
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT n.photo_id, n.author_name, n.body, n.created_at, p.filename "
            "FROM photo_notes n JOIN photos p ON p.id = n.photo_id "
            f"WHERE {' AND '.join(where)} ORDER BY n.created_at DESC, n.id",
            params,
        ).fetchall()
    return [dict(row) for row in rows]
