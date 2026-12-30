"""Re-checks automatic face tags against the manually tagged ones.

Every incremental `faces` run (recognition._run_refresh) does this before it
matches untagged faces, with the same rule (recognition._pick_person,
rejections included) and the same manual-only references. For each face with
`tag_source = 'auto'`:

- kept: the rule still picks the same individual;
- moved: it now picks someone else (the tag stays 'auto');
- removed: it now picks nobody;
- skipped: nothing to judge it by -- its individual has no manually tagged
  face, or there is no usable crop.

The worker's `recheck` step is the preview: it logs what the next `faces` run
would change and changes no tag or description (crops may still be embedded
and cached, as any matching run does). Manual tags are never touched. A change
made here records no rejection -- that means a person said "not them".

Scores the crop stored with each tag, so auto-tagged originals aren't read.
"""

import logging
import threading
from typing import Optional

from . import enrich, jobs, people, pet_embedding, recognition
from .database import get_connection, repair_representative_thumbnails

logger = logging.getLogger(__name__)


class _Progress:
    """Same shape as recognition._RefreshProgress; holds the FACES slot."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self, status: str = "idle") -> None:
        with self._lock:
            self._state = {
                "status": status,
                "processed": 0,
                "total": 0,
                "kept": 0,
                "moved": 0,
                "removed": 0,
                "skipped": 0,
                "error": None,
            }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def set_total(self, total: int) -> None:
        with self._lock:
            self._state["total"] = total

    def record_recheck(self, outcome: str) -> None:
        with self._lock:
            self._state["processed"] += 1
            self._state[outcome] += 1

    def end(self, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            self._state["status"] = status
            self._state["error"] = error
            jobs.release(jobs.FACES)


progress = _Progress()
_thread: Optional[threading.Thread] = None


def start() -> dict:
    """The preview: the worker's `recheck` step."""
    global _thread
    jobs.try_claim(jobs.FACES)  # raises jobs.JobBusy if any job is running
    progress.reset("running")
    logger.info("Starting face tag re-check (report only)")
    _thread = jobs.run_in_thread(jobs.FACES, _preview)
    return progress.snapshot()


def _auto_faces(kind: str) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT f.id, f.photo_id, f.x1, f.y1, f.x2, f.y2, f.person_id, f.thumbnail, f.embedding, "
            "f.embedding_model, f.match_confidence, p.filename FROM faces f JOIN photos p ON p.id = f.photo_id "
            "WHERE f.tag_source = 'auto' AND f.person_id IS NOT NULL AND f.kind = %s ORDER BY p.filename, f.id",
            (kind,),
        ).fetchall()
    return [dict(row) for row in rows]


def _apply(face: dict, person_id: Optional[str], score: float) -> bool:
    """Move the tag to `person_id`, or remove it (None). False if the tag
    changed since it was read, e.g. the user corrected it meanwhile."""
    unchanged = "WHERE id = %s AND tag_source = 'auto' AND person_id = %s"
    with get_connection() as conn:
        if person_id is None:
            cursor = conn.execute(
                "UPDATE faces SET person_id = NULL, thumbnail = NULL, tag_source = NULL, match_confidence = NULL "
                + unchanged,
                (face["id"], face["person_id"]),
            )
        else:
            cursor = conn.execute(
                "UPDATE faces SET person_id = %s, match_confidence = %s " + unchanged,
                (person_id, score, face["id"], face["person_id"]),
            )
        if not cursor.rowcount:
            return False
        people._clear_description(conn, face["photo_id"])
        repair_representative_thumbnails(conn, [face["person_id"], person_id])
        conn.commit()
    return True


def recheck(apply: bool, report) -> None:
    """Re-check every automatic tag, counting outcomes on `report`; stops early
    when the job is cancelled. Changes are made only when `apply`."""
    changed_photos: set[str] = set()
    recognition._backfill_missing_reference_thumbnails()
    names = recognition._individual_names()

    plans = []
    for kind in recognition.KINDS:
        faces = _auto_faces(kind)
        if not faces:
            continue
        try:
            references = recognition._reference_embeddings(kind)
            rejections = recognition._rejection_embeddings(kind)
        except pet_embedding.PetRecognitionNotConfigured as exc:
            logger.warning("Re-check: skipping pets: %s", exc)
            continue
        plans.append((kind, faces, references, rejections))
    report.set_total(sum(len(faces) for _, faces, _, _ in plans))

    for kind, faces, references, rejections in plans:
        threshold = recognition._match_threshold(kind)
        reject_threshold = recognition._reject_threshold(kind)
        ids, matrix = recognition._reference_matrix(references) if references else ([], None)
        for face in faces:
            if jobs.cancelled():
                break
            current = face["person_id"]
            embedding = None
            if current in references and face["thumbnail"]:
                try:
                    embedding = recognition._stored_embedding("faces", face, kind)
                except pet_embedding.PetRecognitionNotConfigured as exc:
                    logger.warning("Re-check: skipping a pet: %s", exc)
            if embedding is None:
                report.record_recheck("skipped")
                continue

            ranked = recognition._rank_references(embedding, ids, matrix)
            person_id, score, _ = recognition._pick_person(
                face, embedding, ranked, threshold, rejections, reject_threshold
            )
            if person_id == current:
                report.record_recheck("kept")
                continue
            if apply and not _apply(face, person_id, score):
                report.record_recheck("skipped")
                continue

            was = f"{names.get(current, current)} (now scores {dict(ranked)[current]:.4f})"
            if person_id is None:
                logger.info(
                    "Re-check: %s %s from a face in %s (threshold %.4f)",
                    "removed" if apply else "would remove",
                    was,
                    face["filename"],
                    threshold,
                )
            else:
                logger.info(
                    "Re-check: %s a face in %s from %s to %s (%.4f)",
                    "moved" if apply else "would move",
                    face["filename"],
                    was,
                    names.get(person_id, person_id),
                    score,
                )
            report.record_recheck("removed" if person_id is None else "moved")
            if apply:
                changed_photos.add(face["photo_id"])

    for photo_id in sorted(changed_photos):
        if jobs.cancelled():
            break  # the descriptions step writes the rest
        enrich.enrich_description(photo_id)


async def _preview() -> None:
    try:
        recheck(False, progress)
        result = progress.snapshot()
        logger.info(
            "Re-check %s: %d kept, %d to move, %d to remove, %d skipped -- report only, nothing changed; "
            "the faces step applies this",
            "cancelled" if jobs.cancelled() else "completed",
            result["kept"],
            result["moved"],
            result["removed"],
            result["skipped"],
        )
        progress.end("cancelled" if jobs.cancelled() else "completed")
    except Exception as exc:
        if not isinstance(exc, recognition.FaceRecognitionNotConfigured):
            logger.exception("Face tag re-check failed")
        progress.end("error", str(exc))
