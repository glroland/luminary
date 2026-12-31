"""Catalog of named individuals, and manual face-tagging against that
catalog (`faces.person_id`) -- see routers/individuals.py and
routers/faces.py. Distinct from sync.py's Florence-2 face *detection*: this
module never detects anything, it only records a user's manual assignment
of an already-detected face (storage.get_faces/replace_faces) to a person.
See recognition.py for the *automatic* counterpart -- "Refresh Faces"
auto-assigns `person_id` to other faces by embedding similarity against the
faces this module tags manually, writing the same columns tag_face does
(plus `tag_source`/`match_confidence` -- see faces.tag_source's comment in
db/create_tables.sql) so both kinds of tag render the same way everywhere.

Tagging a face also crops that face's rectangle out of the photo's original
bytes, storing that crop both on the face itself (`faces.thumbnail`, so the
management page can list every face ever tagged to a person) and as the
individual's `representative_thumbnail` (the most recently tagged face
"wins" there -- it's a single quick-reference avatar, e.g. PhotoModal's
People list, not a gallery). `faces.thumbnail` is only ever non-NULL while
`person_id` is also set -- untag_face/delete_individual clear both
together, so that pairing is never violated.

Nothing here rewrites `photos.description` (see enrich.py), even though it
names the people tagged in a photo: that is an LLM call plus one embedding
per sentence, too heavy to run in the API during a tagging session. The
worker's daily `descriptions` step rewrites every description. Until then,
adding a tag leaves the old text in place, while removing a name from a
photo (untag, re-tag to someone else, deleting an individual) clears the
description and its embeddings, so a wrong name is never shown or searched.

Untagging a face that recognition.py *auto*-tagged also records a
`face_rejections` row (the crop, the wrong match's score and the threshold
then in force), which recognition.py uses as a negative example so the
mistake doesn't come back. Manual untags aren't recorded: they're usually
a misclick or a correction to a reference, and removing a manual tag
already removes it from the references. Manually tagging a face removes an
overlapping rejection for that person; deleting an individual removes
theirs.
"""

import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from PIL import Image, ImageOps

from . import embeddings, storage
from .config import get_face_match_threshold, get_pet_match_threshold
from .database import get_connection, repair_representative_thumbnails

logger = logging.getLogger(__name__)

# Two boxes in the same photo count as the same face at or above this IoU.
REJECTION_MATCH_IOU = 0.5

# Smaller than storage.THUMBNAIL_SIZE -- this is a cropped face, not a
# whole-photo preview.
REPRESENTATIVE_THUMBNAIL_SIZE = (160, 160)


def list_individuals() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, name, kind, (representative_thumbnail IS NOT NULL) AS has_representative_thumbnail, "
            "created_at, group_id, sort_order FROM individuals ORDER BY sort_order NULLS LAST, name"
        ).fetchall()
        return [dict(row) for row in rows]


def list_unmatched_photo_ids() -> list[str]:
    """Ids of photos where a human face was detected but none of the photo's
    human faces is tagged to anyone -- backs the sidebar's "Unknown /
    Unmatched" entry under "By Individual". Pets don't count either way."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT f.photo_id FROM faces f WHERE f.kind = 'person' AND NOT EXISTS ("
            "SELECT 1 FROM faces t WHERE t.photo_id = f.photo_id AND t.kind = 'person' "
            "AND t.person_id IS NOT NULL)"
        ).fetchall()
        return [row["photo_id"] for row in rows]


def list_photo_ids_for_individual(person_id: str) -> list[str]:
    """Ids of the photos with a face tagged to this individual -- photo ids
    only (no face crops), which is all the sidebar's "By Individual" filter
    needs and is safe to show a guest; the faces themselves are Manage data."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT photo_id FROM faces WHERE person_id = %s", (person_id,)
        ).fetchall()
        return [row["photo_id"] for row in rows]


INDIVIDUAL_KINDS = ("person", "pet")


class KindMismatch(Exception):
    """A face can only be tagged to an individual of its own kind -- a
    detected dog is never a catalogued person, or the other way round.
    Mapped to a 409 by routers/faces.py."""


def create_individual(
    name: str, kind: str = "person", group_id: Optional[str] = None, sort_order: Optional[int] = None
) -> dict:
    """Raises psycopg.errors.UniqueViolation (via get_connection, which logs
    and re-raises any psycopg.Error) if `name` is already catalogued --
    left for the router to map to a 409, rather than checked here first and
    racing a concurrent insert of the same name."""
    individual_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO individuals (id, name, kind, created_at, group_id, sort_order) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (individual_id, name, kind, created_at, group_id, sort_order),
        )
        conn.commit()
    return {
        "id": individual_id,
        "name": name,
        "kind": kind,
        "has_representative_thumbnail": False,
        "created_at": created_at,
        "group_id": group_id,
        "sort_order": sort_order,
    }


def get_individual(person_id: str) -> Optional[dict]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, name, kind, (representative_thumbnail IS NOT NULL) AS has_representative_thumbnail, "
            "created_at, group_id, sort_order FROM individuals WHERE id = %s",
            (person_id,),
        ).fetchone()
        return dict(row) if row else None


def update_individual(person_id: str, changes: dict) -> Optional[dict]:
    """Update an individual's `name`, `group_id` and/or `sort_order` -- only
    the keys present in `changes` are written (None clears group/order).
    Returns the updated row, or None if `person_id` doesn't exist. Raises
    psycopg.errors.UniqueViolation (see create_individual's docstring) if
    `name` collides with another individual."""
    allowed = [key for key in ("name", "group_id", "sort_order") if key in changes]
    with get_connection() as conn:
        if allowed:
            assignments = ", ".join(f"{key} = %s" for key in allowed)
            cursor = conn.execute(
                f"UPDATE individuals SET {assignments} WHERE id = %s",
                [changes[key] for key in allowed] + [person_id],
            )
            conn.commit()
            if cursor.rowcount == 0:
                return None
    return get_individual(person_id)


# --- Groups -----------------------------------------------------------------
# Optional grouping of individuals/pets for the sidebar's "By Individual".


def list_groups() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, name, sort_order FROM individual_groups ORDER BY sort_order NULLS LAST, name"
        ).fetchall()
        return [dict(row) for row in rows]


def create_group(name: str, sort_order: Optional[int] = None) -> dict:
    """Raises psycopg.errors.UniqueViolation on a duplicate name."""
    group_id = str(uuid.uuid4())
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO individual_groups (id, name, sort_order) VALUES (%s, %s, %s)",
            (group_id, name, sort_order),
        )
        conn.commit()
    return {"id": group_id, "name": name, "sort_order": sort_order}


def update_group(group_id: str, changes: dict) -> Optional[dict]:
    """Same partial-update contract as update_individual."""
    allowed = [key for key in ("name", "sort_order") if key in changes]
    with get_connection() as conn:
        if allowed:
            assignments = ", ".join(f"{key} = %s" for key in allowed)
            cursor = conn.execute(
                f"UPDATE individual_groups SET {assignments} WHERE id = %s",
                [changes[key] for key in allowed] + [group_id],
            )
            conn.commit()
            if cursor.rowcount == 0:
                return None
        row = conn.execute(
            "SELECT id, name, sort_order FROM individual_groups WHERE id = %s", (group_id,)
        ).fetchone()
        return dict(row) if row else None


def group_exists(group_id: str) -> bool:
    with get_connection() as conn:
        return conn.execute("SELECT 1 FROM individual_groups WHERE id = %s", (group_id,)).fetchone() is not None


def delete_group(group_id: str) -> bool:
    """Delete a group; its members become ungrouped (never deleted)."""
    with get_connection() as conn:
        conn.execute("UPDATE individuals SET group_id = NULL WHERE group_id = %s", (group_id,))
        cursor = conn.execute("DELETE FROM individual_groups WHERE id = %s", (group_id,))
        conn.commit()
        return cursor.rowcount > 0


def _clear_description(conn, photo_id: str) -> None:
    """Drop a description that may name the wrong person, with its search
    embeddings, inside the caller's transaction. The worker's `descriptions`
    step writes a new one."""
    conn.execute("UPDATE photos SET description = NULL WHERE id = %s", (photo_id,))
    conn.execute(
        "DELETE FROM photo_embeddings WHERE photo_id = %s AND source_type = %s",
        (photo_id, embeddings.SOURCE_DESCRIPTION),
    )


def delete_individual(person_id: str) -> bool:
    """Delete an individual and untag every face tagged to them, manual or
    auto (no FK cascade -- see db/create_tables.sql -- so that's done
    explicitly here, same pattern as storage.delete_photo clearing a
    photo's faces). Returns whether the individual existed.

    Clears the description of every photo that had a face tagged to them
    (read *before* the UPDATE below clears person_id)."""
    with get_connection() as conn:
        affected_photo_ids = [
            row["photo_id"]
            for row in conn.execute(
                "SELECT DISTINCT photo_id FROM faces WHERE person_id = %s", (person_id,)
            ).fetchall()
        ]
        conn.execute(
            "UPDATE faces SET person_id = NULL, thumbnail = NULL, tag_source = NULL, match_confidence = NULL "
            "WHERE person_id = %s",
            (person_id,),
        )
        conn.execute("DELETE FROM face_rejections WHERE person_id = %s", (person_id,))
        conn.execute("DELETE FROM album_individuals WHERE individual_id = %s", (person_id,))
        cursor = conn.execute("DELETE FROM individuals WHERE id = %s", (person_id,))
        for photo_id in affected_photo_ids:
            _clear_description(conn, photo_id)
        conn.commit()

    return cursor.rowcount > 0


def get_representative_thumbnail(person_id: str) -> Optional[bytes]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT representative_thumbnail FROM individuals WHERE id = %s", (person_id,)
        ).fetchone()
        return row["representative_thumbnail"] if row else None


def list_faces_for_individual(person_id: str) -> list[dict]:
    """Every face currently tagged to `person_id` -- the data behind the
    management page's per-individual accordion. Newest photo first (undated
    photos last), id as a stable tiebreak."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT f.id, f.photo_id, f.tag_source, f.match_confidence FROM faces f "
            "JOIN photos p ON p.id = f.photo_id WHERE f.person_id = %s "
            "ORDER BY p.created_at DESC NULLS LAST, f.id",
            (person_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def list_rejections_for_individual(person_id: str) -> list[dict]:
    """Every face untagged after being auto-matched to `person_id` (see
    this module's docstring) -- id and photo only, never the crop bytes;
    those are served per rejection by get_rejection_thumbnail."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT r.id, r.photo_id FROM face_rejections r LEFT JOIN photos p ON p.id = r.photo_id "
            "WHERE r.person_id = %s ORDER BY p.created_at DESC NULLS LAST, r.id",
            (person_id,),
        ).fetchall()
        return [dict(row) for row in rows]


def get_rejection_thumbnail(rejection_id: str) -> Optional[bytes]:
    with get_connection() as conn:
        row = conn.execute("SELECT thumbnail FROM face_rejections WHERE id = %s", (rejection_id,)).fetchone()
        return row["thumbnail"] if row else None


def delete_rejection(rejection_id: str) -> bool:
    """Forget one rejection, so recognition.py may match that face to the
    individual again on a later run. Returns whether it existed."""
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM face_rejections WHERE id = %s", (rejection_id,))
        conn.commit()
        return cursor.rowcount > 0


def get_face_thumbnail(face_id: str) -> Optional[bytes]:
    with get_connection() as conn:
        row = conn.execute("SELECT thumbnail FROM faces WHERE id = %s", (face_id,)).fetchone()
        return row["thumbnail"] if row else None


def _record_rejection(conn, face_id: str) -> None:
    """If `face_id` carries an *auto* tag that is about to be removed or
    changed by hand, recognition.py got it wrong: keep the crop and score as a
    face_rejections row (recognition.py uses it as a negative example) before
    the caller's UPDATE discards them. A manual tag records nothing -- see
    this module's docstring."""
    kind_row = conn.execute("SELECT kind FROM faces WHERE id = %s", (face_id,)).fetchone()
    # The match threshold in force when the (wrong) auto-match was made is the
    # one for the face's own kind -- pets use a different scale.
    match_threshold = (
        get_pet_match_threshold() if kind_row and kind_row["kind"] == "pet" else get_face_match_threshold()
    )
    conn.execute(
        "INSERT INTO face_rejections (id, person_id, photo_id, x1, y1, x2, y2, thumbnail, "
        "match_confidence, rejected_at_threshold) "
        "SELECT %s, person_id, photo_id, x1, y1, x2, y2, thumbnail, match_confidence, %s "
        "FROM faces WHERE id = %s AND tag_source = 'auto' AND person_id IS NOT NULL "
        "AND thumbnail IS NOT NULL",
        (str(uuid.uuid4()), match_threshold, face_id),
    )


def untag_face(face_id: str) -> bool:
    """Clear a face's tag (person_id, thumbnail, tag_source, and
    match_confidence together -- see this module's docstring) without
    deleting the face/detection itself -- works the same whether the tag
    was manual or recognition.py's auto-match. Returns whether the face
    existed.

    Clears the photo's description (which named the person) in the same
    transaction -- see this module's docstring. `RETURNING photo_id` gives
    the photo without a second query."""
    with get_connection() as conn:
        _record_rejection(conn, face_id)
        previous = conn.execute("SELECT person_id FROM faces WHERE id = %s", (face_id,)).fetchone()
        cursor = conn.execute(
            "UPDATE faces SET person_id = NULL, thumbnail = NULL, tag_source = NULL, match_confidence = NULL "
            "WHERE id = %s RETURNING photo_id",
            (face_id,),
        )
        row = cursor.fetchone()
        if row:
            _clear_description(conn, row["photo_id"])
            repair_representative_thumbnails(conn, [previous["person_id"]])
        conn.commit()

    return row is not None


def confirm_faces(person_id: str, face_ids: list[str]) -> list[str]:
    """Turn `person_id`'s *auto* tags among `face_ids` into manual ones, which
    from then on are ordinary manual tags (matching references included).
    Returns the ids confirmed.

    A manual tag, whoever it names, is never written to: the `auto` and
    `person_id` conditions are part of the UPDATE itself, so a face that
    changed since the caller listed it is skipped rather than overwritten.
    Skipped ids (manual, stale, unknown) are not an error. Database only:
    who is in a photo doesn't change, so no description is touched."""
    with get_connection() as conn:
        confirmed = conn.execute(
            "UPDATE faces SET tag_source = 'manual', match_confidence = NULL "
            "WHERE id = ANY(%s) AND person_id = %s AND tag_source = 'auto' "
            "RETURNING id, photo_id, x1, y1, x2, y2",
            (face_ids, person_id),
        ).fetchall()
        for face in confirmed:
            _delete_overlapping_rejections(conn, person_id, face)
        conn.commit()
    return [face["id"] for face in confirmed]


def _delete_overlapping_rejections(conn, person_id: str, face: dict) -> None:
    """A manual "this is them" overrides an earlier "not them" rejection of
    the same face (same photo, overlapping box -- its id may differ if the
    photo was re-detected since)."""
    for rejection in conn.execute(
        "SELECT id, x1, y1, x2, y2 FROM face_rejections WHERE person_id = %s AND photo_id = %s",
        (person_id, face["photo_id"]),
    ).fetchall():
        if box_iou(dict(face), dict(rejection)) >= REJECTION_MATCH_IOU:
            conn.execute("DELETE FROM face_rejections WHERE id = %s", (rejection["id"],))


def box_iou(a: dict, b: dict) -> float:
    """Intersection-over-union of two x1/y1/x2/y2 boxes."""
    width = min(a["x2"], b["x2"]) - max(a["x1"], b["x1"])
    height = min(a["y2"], b["y2"]) - max(a["y1"], b["y1"])
    if width <= 0 or height <= 0:
        return 0.0
    inter = width * height
    union = (a["x2"] - a["x1"]) * (a["y2"] - a["y1"]) + (b["x2"] - b["x1"]) * (b["y2"] - b["y1"]) - inter
    return inter / union if union > 0 else 0.0


# A pet's box is the whole animal, tight to the body; a small margin keeps
# ears and tail tips in its crop. A human face box is used as detected.
PET_CROP_MARGIN = 0.1


def crop_face_thumbnail(original_bytes: bytes, box: dict) -> Optional[bytes]:
    """Crop `box` (x1/y1/x2/y2, in the same EXIF-transposed pixel space
    sync.py's face detection used -- see storage.replace_faces) out of a
    photo's original bytes, downscaled to a small representative
    thumbnail. Best-effort: returns None if the image can't be decoded,
    same as sync.py's own thumbnailing. Public (not `_`-prefixed) because
    recognition.py reuses it for the same crop, both for embedding a
    candidate face and for storing its thumbnail once auto-tagged."""
    try:
        with Image.open(io.BytesIO(original_bytes)) as raw_image:
            with ImageOps.exif_transpose(raw_image) as image:
                rgb_image = image.convert("RGB")
    except Exception:
        logger.warning("Could not decode original image to crop a tagged face", exc_info=True)
        return None

    # A stored box can be degenerate (zero/negative area) or lie outside the
    # image (e.g. detected in a different pixel space than the one decoded
    # here); PIL then yields an empty crop and JPEG save raises "cannot write
    # empty image". Clamp to the image, and treat an empty result as "no crop".
    width, height = rgb_image.size
    left, right = min(box["x1"], box["x2"]), max(box["x1"], box["x2"])
    top, bottom = min(box["y1"], box["y2"]), max(box["y1"], box["y2"])
    if box.get("kind") == "pet":
        margin_x, margin_y = (right - left) * PET_CROP_MARGIN, (bottom - top) * PET_CROP_MARGIN
        left, right, top, bottom = left - margin_x, right + margin_x, top - margin_y, bottom + margin_y
    x1 = max(0, int(left))
    y1 = max(0, int(top))
    x2 = min(width, int(right))
    y2 = min(height, int(bottom))
    if x2 <= x1 or y2 <= y1:
        logger.warning("Face box %s is empty or outside the %dx%d image; skipping crop", box, width, height)
        return None

    crop = rgb_image.crop((x1, y1, x2, y2))
    crop.thumbnail(REPRESENTATIVE_THUMBNAIL_SIZE)
    buffer = io.BytesIO()
    crop.save(buffer, "JPEG")
    return buffer.getvalue()


def _crop_for_face(face: dict) -> Optional[bytes]:
    """Crop `face`'s box out of its photo's original. None if the original
    can't be read or decoded (logged); never raises."""
    with get_connection() as conn:
        photo = conn.execute("SELECT filename FROM photos WHERE id = %s", (face["photo_id"],)).fetchone()
    if not photo:
        return None
    try:
        original_bytes = storage.read_original_bytes(dict(photo))
    except Exception:
        logger.warning("Could not read original for face %s from the photos backend", face["id"], exc_info=True)
        return None
    return crop_face_thumbnail(original_bytes, face) if original_bytes else None


def finish_tag(face_id: str, person_id: str) -> None:
    """The slow half of `tag_face(..., defer_slow_work=True)`: store the face
    crop (on the face, and as the individual's representative thumbnail --
    only when the crop succeeds, so a transient failure doesn't blank that
    person's avatar). Best-effort,
    never raises. Skips quietly if the face was re-tagged or untagged in the
    meantime, so a stale task can't overwrite newer state."""
    try:
        with get_connection() as conn:
            face = conn.execute(
                "SELECT id, photo_id, x1, y1, x2, y2, person_id FROM faces WHERE id = %s", (face_id,)
            ).fetchone()
        if not face or face["person_id"] != person_id:
            return
        thumbnail = _crop_for_face(dict(face))
        if thumbnail:
            with get_connection() as conn:
                updated = conn.execute(
                    "UPDATE faces SET thumbnail = %s WHERE id = %s AND person_id = %s",
                    (thumbnail, face_id, person_id),
                )
                if updated.rowcount:
                    conn.execute(
                        "UPDATE individuals SET representative_thumbnail = %s WHERE id = %s",
                        (thumbnail, person_id),
                    )
                conn.commit()
    except Exception:
        logger.warning("Deferred work after tagging face %s failed", face_id, exc_info=True)


def tag_face(face_id: str, person_id: str, defer_slow_work: bool = False) -> Optional[dict]:
    """Assign `person_id` to face `face_id`. Returns the updated face row
    (plus `photo_id`), or None if the face or the individual doesn't exist.

    With `defer_slow_work=False` (the default) this also crops the face out
    of the original (stored as `faces.thumbnail` and as the individual's
    representative thumbnail) before returning. With `defer_slow_work=True` only the cheap database write
    happens here -- `faces.thumbnail` is cleared so a stale crop from an
    earlier tagging never survives -- and the caller must run
    `finish_tag(face_id, person_id)` afterwards (routers/faces.py does, as a
    background task). Reading the original off the photos backend is what
    made this slow on a large library.

    Always sets `tag_source = 'manual'` (and clears `match_confidence`),
    even if the face was previously auto-tagged by recognition.py -- a
    manual tag always wins over, and replaces, an auto one.

    Raises KindMismatch if the face's kind (person/pet) differs from the
    individual's."""
    with get_connection() as conn:
        face = conn.execute(
            "SELECT id, photo_id, x1, y1, x2, y2, kind, species, person_id FROM faces WHERE id = %s", (face_id,)
        ).fetchone()
        if not face:
            return None
        individual = conn.execute("SELECT id, kind FROM individuals WHERE id = %s", (person_id,)).fetchone()
        if not individual:
            return None
        # "person" (a human face) <-> individual.kind "person"; a pet box
        # <-> "pet". Checked before any I/O or write.
        if face["kind"] != individual["kind"]:
            raise KindMismatch(f"A {face['kind']} face can't be tagged to a {individual['kind']}")

    thumbnail = None
    if not defer_slow_work:
        thumbnail = _crop_for_face(dict(face))

    with get_connection() as conn:
        _delete_overlapping_rejections(conn, person_id, face)
        # Changing an auto tag to someone else is also "not them" for the
        # one it named.
        if face["person_id"] != person_id:
            _record_rejection(conn, face_id)
        conn.execute(
            "UPDATE faces SET person_id = %s, thumbnail = %s, tag_source = 'manual', match_confidence = NULL "
            "WHERE id = %s",
            (person_id, thumbnail, face_id),
        )
        if face["person_id"] not in (None, person_id):
            _clear_description(conn, face["photo_id"])
        if thumbnail:
            conn.execute(
                "UPDATE individuals SET representative_thumbnail = %s WHERE id = %s",
                (thumbnail, person_id),
            )
        if face["person_id"] != person_id:
            repair_representative_thumbnails(conn, [face["person_id"]])
        conn.commit()

    return {
        "id": face["id"],
        "photo_id": face["photo_id"],
        "x1": face["x1"],
        "y1": face["y1"],
        "x2": face["x2"],
        "y2": face["y2"],
        "person_id": person_id,
        "tag_source": "manual",
        "kind": face["kind"],
        "species": face["species"],
    }
