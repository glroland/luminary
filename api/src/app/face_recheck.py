"""Reports what re-checking the automatic face tags against the manually
tagged ones would change. The worker's `recheck` step, and nothing else, runs
it: it never changes a tag or description (crops may still be embedded and
cached, as any matching run does), and the `faces` step does not call it.

For each face with `tag_source = 'auto'`, using the matching rule
(recognition._pick_person, rejections included) and manual-only references:

- kept: the rule still picks the same individual;
- would move: it now picks someone else;
- would remove: it now picks nobody;
- skipped: nothing to judge it by -- its individual has no manually tagged
  face, or there is no usable crop.

Embeddings are cached; a person's face with none is embedded from its original,
a pet's from the stored crop.
"""

import logging
import threading
from typing import Optional

from . import jobs, pet_embedding, recognition
from .database import get_connection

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

    def record(self, outcome: str) -> None:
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
    """The worker's `recheck` step."""
    global _thread
    jobs.try_claim(jobs.FACES)  # raises jobs.JobBusy if any job is running
    progress.reset("running")
    logger.info("Starting face tag re-check (report only)")
    _thread = jobs.run_in_thread(jobs.FACES, _run)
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


def recheck() -> None:
    """Re-check every automatic tag, counting outcomes on `progress`; stops
    early when the job is cancelled."""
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
    progress.set_total(sum(len(faces) for _, faces, _, _ in plans))

    for kind, faces, references, rejections in plans:
        threshold = recognition._match_threshold(kind)
        reject_threshold = recognition._reject_threshold(kind)
        ids, matrix = recognition._reference_matrix(references) if references else ([], None)
        embeddings = {}
        if kind == "person":
            judged = [face for face in faces if face["person_id"] in references]
            embeddings = recognition._face_embeddings("faces", judged)
        for face in faces:
            if jobs.cancelled():
                break
            current = face["person_id"]
            embedding = None
            if kind == "person":
                embedding = embeddings.get(face["id"]) if current in references else None
                if embedding is not None and not embedding.any():
                    embedding = None  # no face landmarks
            elif current in references and face["thumbnail"]:
                try:
                    embedding = recognition._stored_embedding("faces", face, kind)
                except pet_embedding.PetRecognitionNotConfigured as exc:
                    logger.warning("Re-check: skipping a pet: %s", exc)
            if embedding is None:
                progress.record("skipped")
                continue

            ranked = recognition._rank_references(embedding, ids, matrix)
            person_id, score, _ = recognition._pick_person(
                face, embedding, ranked, threshold, rejections, reject_threshold, recognition._veto_rules(kind)
            )
            if person_id == current:
                progress.record("kept")
                continue

            was = f"{names.get(current, current)} (now scores {dict(ranked)[current]:.4f})"
            if person_id is None:
                logger.info(
                    "Re-check: would remove %s from a face in %s (threshold %.4f)",
                    was,
                    face["filename"],
                    threshold,
                )
            else:
                logger.info(
                    "Re-check: would move a face in %s from %s to %s (%.4f)",
                    face["filename"],
                    was,
                    names.get(person_id, person_id),
                    score,
                )
            progress.record("removed" if person_id is None else "moved")


async def _run() -> None:
    try:
        recheck()
        result = progress.snapshot()
        logger.info(
            "Re-check %s: %d kept, %d would move, %d would be removed, %d skipped -- report only, nothing changed",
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
