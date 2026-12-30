"""Automatic face recognition ("Refresh Faces", POST /api/faces/refresh):
matches already-detected-but-untagged faces (sync.py's face_detection.py
step -- this module never detects anything, only recognizes) against
the individuals a user has already manually tagged at least one face for
(people.tag_face), auto-assigning `faces.person_id` wherever the match is
confident enough. The goal is to need exactly one manual tag per person,
not one per photo they appear in.

start_refresh() has three callers: the management page's own "Refresh
Faces" button, under the "Refresh metadata" controls alongside sync/
descriptions/locations (for on-demand re-matching -- e.g. right after
manually tagging someone, without waiting for/triggering a full resync);
that same page's "Full Face Refresh" button, deliberately kept down in
its danger zone next to "Purge database" rather than next to the first
one, since it's destructive in a way the first one isn't (see below); and,
as of sync.py's _trigger_face_refresh, every successful "Refresh" (sync)
too, so newly detected faces get matched without a second click. Both
UI buttons go through the same route, `POST /api/faces/refresh`
(routers/faces.py), distinguished by its `full` query param. try_start()'s
"already running" guard (below) makes all three mutually harmless --
whichever gets there first just gets polled to completion by the others;
`FaceRefreshStatus.full` records which scope that in-flight (or
most-recently-finished) run actually is, so a poller -- including the
page resuming after a reload -- can tell which button's progress it's
looking at without having to be the one that started it.

The two scopes are chosen via start_refresh(full=...). The management
page no longer has a button for it; sync.py's post-sync trigger uses
the default, `full=False` (the "Full Face Refresh" button passes True): incremental, only ever matching still-untagged
faces (candidate_faces()'s `person_id IS NULL`), cheap/idempotent to run
any time, including after every single sync.

The management page's "Full Face Refresh" button passes `full=True`,
which is a fundamentally bigger, destructive operation: the premise (per
the person clicking it) is that
LUMINARY_FACE_DETECTION_THRESHOLD/LUMINARY_FACE_MIN_SIZE were just
changed, which means every existing face *box* in the library -- not just
the person_id tags on them -- was detected under settings that no longer
apply, and is itself stale. So `full=True` doesn't just re-match; it
re-runs face_detection.detect_faces for every already-indexed photo
against the *current* settings and replaces that photo's faces
(storage.replace_faces) before matching starts at all (_redetect_photo_
faces/_redetect_all_faces). storage.replace_faces deletes-then-reinserts
with fresh ids -- the exact same "re-detection also wipes tags" behavior
sync.py's own content-change path already has (see its module docstring),
just triggered by a settings change instead of a file change. That means
a full refresh deletes *every* tag in the library, manual or auto, not
only auto ones -- a box detected under the old sensitivity may not even
be the same face (or exist at all) under the new one, so a tag pointing
at it is exactly as stale as the box itself. This is a deliberate,
confirmed trade-off (not a bug): after a full refresh, every individual
needs at least one face manually re-tagged before _reference_embeddings
has anything to match future candidates against again -- the matching
phase that follows will legitimately report 0 matches until that happens.

Embeddings come from facenet-pytorch's `InceptionResnetV1(pretrained=
"vggface2")` -- a torch-native model, deliberately not DeepFace (which
would additionally require TensorFlow, a second multi-GB ML framework,
alongside the torch/transformers stack Florence-2 already requires -- see
requirements.txt's comment). This module only ever uses that embedding
half, applied to crops of boxes that already exist -- the boxes themselves
come from sync.py's indexing pipeline, via face_detection.py (which *does*
use facenet-pytorch's own MTCNN, as of switching face detection off of
Florence-2's <OD> task -- see that module's docstring for why). This
module still doesn't use MTCNN's alignment step (eye/landmark-based
rotation/cropping before embedding) -- see below.

Two safety invariants, both load-bearing for correctness -- both are
about the *matching* step specifically, and deliberately don't apply to
full=True's redetect step above, which is a different, explicitly
destructive operation the person triggering it has already opted into:

1. Auto-tagging (_process_photo_faces) only ever writes to faces where
   `person_id IS NULL`, so a manual correction can never be clobbered.
   (Existing *auto* tags are re-judged separately, by face_recheck.py, at
   the start of an incremental run; manual ones never are.) Matching itself,
   and an incremental (`full=False`) run is cheap/idempotent after the
   first pass (only genuinely new untagged faces, e.g. from a later sync,
   do any work).
2. Reference embeddings (_reference_embeddings) are built *only* from
   `tag_source = 'manual'` faces, never from previously auto-matched ones.
   An incorrect auto-match must never become a future reference that
   reinforces itself -- that compounding-error path is exactly what this
   restriction closes off.

No embeddings are persisted -- every refresh run recomputes reference
embeddings (cheap: usually few manually-tagged faces per person, and their
crops are already sitting in `faces.thumbnail`) and re-embeds/re-compares
every still-untagged face (simplest correct behavior: a face that didn't
match last run might match this run if someone tagged more reference faces
for that person since). Revisit only if a real library size makes that
full rescan too slow.

Matching is cosine similarity against `config.get_face_match_threshold()`
(`LUMINARY_FACE_MATCH_THRESHOLD`). Confirmed empirically (not just assumed)
that `InceptionResnetV1`'s output is L2-normalized -- `model(tensor)[0]
.norm()` comes back ~1.0 -- so cosine similarity is a mathematically valid
choice of metric here, as opposed to e.g. raw (non-normalized) Euclidean
distance. That said, there's no reliable published "same person" cosine
cutoff for this exact model/weights combination (unlike the original
FaceNet paper's well-known L2-distance threshold on *its* embeddings) --
the right value is something to tune against your own library's real
photos, not a number to trust blindly. If a run matches nothing,
`_run_refresh` logs the single closest unmatched candidate's actual score
at INFO (so it's visible without changing `LUMINARY_LOG_LEVEL`) -- that's
the number to look at before assuming the threshold, not the code, is
wrong. Setting `LUMINARY_LOG_LEVEL=DEBUG` additionally logs every
candidate's best-match score in `_process_photo_faces`. Both log lines
name the photo's *filename* and the individual's *name* (via
`_individual_names()`), not just `face_id`/`person_id` UUIDs -- an
operator debugging "why didn't this match" needs to go look at the actual
photo and person, not resolve two ids by hand first.

Candidate crops come straight from face_detection.py's MTCNN box
(`sync.py`/`face_detection.detect_faces`), with no face *alignment* step
(no eye/landmark-based rotation/scaling) before embedding -- this module
deliberately doesn't call MTCNN's own alignment-aware detect-and-crop path
(see above), even though MTCNN is now in the pipeline for detection
itself. A loose or off-center box, or the lack of alignment, can suppress
genuine same-person similarity scores across the board, not just for one
unlucky photo -- if real same-person pairs are consistently scoring lower
than expected, this is as likely an explanation as the threshold itself
being wrong.

Whenever _process_photo_faces auto-tags at least one face in a photo, it
also calls enrich.enrich_description(photo_id) once for that photo (not
once per face matched) -- `photos.description` (see enrich.py's module
docstring) is partly composed from the names of individuals tagged in a
photo, so an auto-match here is one of the things that invalidates/
recomputes it, same as people.py's manual tag_face/untag_face.
"""

import asyncio
import io
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import numpy as np
from PIL import Image, ImageOps

from . import enrich, face_detection, jobs, people, pet_embedding, storage
from .config import (
    get_face_match_threshold,
    get_face_reject_threshold,
    get_max_concurrency,
    get_pet_embedding_model,
    get_pet_match_threshold,
    get_pet_reject_threshold,
)
from .database import get_connection, repair_representative_thumbnails

logger = logging.getLogger(__name__)

# Read once at import time -- see config.get_max_concurrency()'s docstring
# for why this isn't re-read per refresh run the way other LUMINARY_*
# settings are read lazily elsewhere in this app.
MAX_CONCURRENCY = get_max_concurrency()
_executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY)

_embedder_lock = threading.Lock()
_embedder = None


class FaceRecognitionNotConfigured(Exception):
    """Raised when the torch/facenet-pytorch dependencies aren't
    installed -- mirrors chat.ChatNotConfigured."""


def _load_embedder():
    """Lazily load and cache facenet-pytorch's embedding model, under a
    lock, on first use -- mirrors chat.py's _load_florence() exactly (see
    its docstring/comments for the rationale: heavy optional dependency,
    deferred import, cached for the life of the process)."""
    global _embedder
    with _embedder_lock:
        if _embedder is not None:
            return _embedder

        try:
            from facenet_pytorch import InceptionResnetV1
        except ImportError as exc:
            raise FaceRecognitionNotConfigured(
                "Face recognition requires the torch/facenet-pytorch dependencies to be installed."
            ) from exc

        logger.info("Loading face recognition model (first use only)")
        _embedder = InceptionResnetV1(pretrained="vggface2").eval()
        logger.info("Face recognition model ready")
        return _embedder


def _embed(image: Image.Image) -> list[float]:
    """Embed a face crop (any size/aspect ratio -- resized here to the
    160x160 InceptionResnetV1 expects) into a 512-d vector. `_load_embedder`
    is called first so a missing dependency surfaces as
    FaceRecognitionNotConfigured before the bare imports below, which
    assume it already succeeded -- same ordering chat.py's
    _run_florence_task uses relative to _load_florence."""
    model = _load_embedder()
    import torch
    from facenet_pytorch import fixed_image_standardization
    from torchvision.transforms.functional import pil_to_tensor

    resized = image.convert("RGB").resize((160, 160))
    tensor = fixed_image_standardization(pil_to_tensor(resized).float()).unsqueeze(0)
    with torch.no_grad():
        embedding = model(tensor)[0]
    return embedding.tolist()


# The two kinds recognition matches, each with its own embedder and its own
# thresholds (and so its own env vars -- named in the logs so an operator
# knows which one to tune). Humans are matched first.
KINDS = ("person", "pet")


def _embed_for(kind: str, image: Image.Image) -> list[float]:
    """Embed a crop with the embedder for `kind`: InceptionResnetV1 for a
    human face, DINOv2 (pet_embedding.py) for a pet. The two vectors live in
    different spaces and must never be compared with each other -- every
    reference/candidate/rejection below is therefore fetched per kind."""
    if kind == "pet":
        return pet_embedding.embed(image)
    return _embed(image)


def _match_threshold(kind: str) -> float:
    return get_pet_match_threshold() if kind == "pet" else get_face_match_threshold()


def _reject_threshold(kind: str) -> float:
    return get_pet_reject_threshold() if kind == "pet" else get_face_reject_threshold()


def _threshold_variable(kind: str) -> str:
    return "LUMINARY_PET_MATCH_THRESHOLD" if kind == "pet" else "LUMINARY_FACE_MATCH_THRESHOLD"


def _cosine_similarity(a, b) -> float:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(a @ b / (norm_a * norm_b))


def _reference_matrix(references: dict[str, list[float]]) -> tuple[list[str], np.ndarray]:
    """(person ids, one L2-normalised row per person) -- built once per
    pass so scoring a candidate is a single matrix-vector product."""
    ids = list(references)
    matrix = np.asarray([references[person_id] for person_id in ids], dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return ids, matrix / norms


def _rank_references(embedding, ids: list[str], matrix: np.ndarray) -> list[tuple[str, float]]:
    """(person id, cosine similarity) best first. A zero vector scores 0,
    like _cosine_similarity."""
    vector = np.asarray(embedding, dtype=np.float64)
    norm = np.linalg.norm(vector)
    scores = matrix @ (vector / norm) if norm else np.zeros(len(ids))
    order = np.argsort(-scores, kind="stable")
    return [(ids[i], float(scores[i])) for i in order]


def _embedder_id(kind: str) -> str:
    """Names the embedder behind a cached `faces.embedding`; a different id
    means the cache is stale and is recomputed."""
    return f"dinov2:{get_pet_embedding_model()}" if kind == "pet" else "facenet:vggface2"


def _cached_embedding(face: dict, embedder_id: str) -> Optional[np.ndarray]:
    raw = face.get("embedding")
    if not raw or face.get("embedding_model") != embedder_id:
        return None
    return np.frombuffer(bytes(raw), dtype=np.float32)


def _mean_embedding(embeddings: list[list[float]]) -> list[float]:
    length = len(embeddings[0])
    return [sum(embedding[i] for embedding in embeddings) / len(embeddings) for i in range(length)]


def _repair_previews() -> None:
    """After the thumbnail backfill, so a face it just cropped can serve."""
    with get_connection() as conn:
        repair_representative_thumbnails(conn)
        conn.commit()


def _backfill_missing_reference_thumbnails() -> None:
    """A face manually tagged *before* `faces.thumbnail` existed has
    `person_id`/`tag_source = 'manual'` set but `thumbnail` still NULL
    forever -- a plain `ALTER TABLE ... ADD COLUMN` never backfills
    existing rows (same gap `database.init_db()`'s `tag_source` backfill
    closes for that column), but unlike that one, fixing this needs real
    I/O (re-reading the photo's original and re-cropping it), not just a
    SQL `UPDATE`, so it can't live in `init_db()` without that module
    importing `storage`/`people` and creating a circular import. Run once
    per refresh, lazily, right before `_reference_embeddings()` needs
    those thumbnails -- a no-op (one cheap query, zero rows) once
    everything's backfilled, so there's no reason to gate this behind a
    separate one-time migration step.

    Without this, `_reference_embeddings()`'s `thumbnail IS NOT NULL`
    filter silently excludes every face tagged this way, so that
    individual has *no* reference embedding at all and can never be
    auto-matched against, no matter what `LUMINARY_FACE_MATCH_THRESHOLD`
    is set to."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, photo_id, x1, y1, x2, y2, kind FROM faces "
            "WHERE tag_source = 'manual' AND person_id IS NOT NULL AND thumbnail IS NULL"
        ).fetchall()
    if not rows:
        return

    by_photo: dict[str, list[dict]] = {}
    for row in rows:
        by_photo.setdefault(row["photo_id"], []).append(dict(row))

    backfilled = 0
    for photo_id, faces in by_photo.items():
        with get_connection() as conn:
            photo = conn.execute("SELECT filename FROM photos WHERE id = %s", (photo_id,)).fetchone()
        if not photo:
            continue
        try:
            original_bytes = storage.read_original_bytes(dict(photo))
        except Exception:
            logger.warning(
                "Could not read original for photo %s while backfilling face thumbnails", photo_id, exc_info=True
            )
            continue
        if not original_bytes:
            continue
        for face in faces:
            thumbnail = people.crop_face_thumbnail(original_bytes, face)
            if not thumbnail:
                continue
            with get_connection() as conn:
                conn.execute("UPDATE faces SET thumbnail = %s WHERE id = %s", (thumbnail, face["id"]))
                conn.commit()
            backfilled += 1

    if backfilled:
        logger.info("Backfilled missing thumbnails for %d pre-existing manually tagged face(s)", backfilled)


def _stored_embedding(table: str, row: dict, kind: str):
    """The embedding of a stored crop, cached on its row (`faces` or
    `face_rejections`), so a run with nothing new loads no model. None if the
    crop can't be decoded."""
    embedder_id = _embedder_id(kind)
    cached = _cached_embedding(row, embedder_id)
    if cached is not None:
        return cached
    try:
        image = Image.open(io.BytesIO(row["thumbnail"]))
    except Exception:
        logger.warning("Could not decode a stored face crop; skipping it", exc_info=True)
        return None
    embedding = np.asarray(_embed_for(kind, image), dtype=np.float32)
    with get_connection() as conn:
        conn.execute(
            f"UPDATE {table} SET embedding = %s, embedding_model = %s WHERE id = %s",
            (embedding.tobytes(), embedder_id, row["id"]),
        )
        conn.commit()
    return embedding


def _reference_embeddings(kind: str = "person") -> dict[str, list[float]]:
    """One mean-pooled embedding per individual, from their manually
    tagged faces' already-stored thumbnails only (see this module's
    docstring for why never auto-matched ones). Individuals with no
    manually tagged face are absent from the result -- nothing to match
    candidates against yet."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, person_id, thumbnail, embedding, embedding_model FROM faces "
            "WHERE tag_source = 'manual' AND person_id IS NOT NULL AND thumbnail IS NOT NULL "
            "AND kind = %s",
            (kind,),
        ).fetchall()

    by_person: dict[str, list] = {}
    for row in rows:
        embedding = _stored_embedding("faces", row, kind)
        if embedding is not None:
            by_person.setdefault(row["person_id"], []).append(embedding)

    return {person_id: _mean_embedding(embeddings) for person_id, embeddings in by_person.items()}


def _rejection_embeddings(kind: str = "person") -> dict[str, list[dict]]:
    """person_id -> that person's rejected faces (people.untag_face's
    face_rejections), each {"id", "photo_id", box, "embedding"}. Unlike
    references these stay separate embeddings, not a mean: averaging would
    blur distinct lookalikes together. Embedded from the stored crop, same
    as _reference_embeddings."""
    with get_connection() as conn:
        # face_rejections has no kind of its own: it is the kind of the
        # individual the face was rejected *for*.
        rows = conn.execute(
            "SELECT r.id, r.person_id, r.photo_id, r.x1, r.y1, r.x2, r.y2, r.thumbnail, r.embedding, "
            "r.embedding_model FROM face_rejections r JOIN individuals i ON i.id = r.person_id WHERE i.kind = %s",
            (kind,),
        ).fetchall()

    by_person: dict[str, list[dict]] = {}
    for row in rows:
        embedding = _stored_embedding("face_rejections", row, kind)
        if embedding is None:
            continue
        entry = {key: row[key] for key in ("id", "photo_id", "x1", "y1", "x2", "y2")}
        entry["embedding"] = embedding
        by_person.setdefault(row["person_id"], []).append(entry)
    return by_person


def _veto_reason(
    face: dict,
    embedding: list[float],
    positive_score: float,
    rejections: list[dict],
    reject_threshold: float,
) -> Optional[tuple[str, str, float]]:
    """Whether a person's rejected faces rule them out for this candidate:
    (reason, rejection id, score against it) or None. Checks: the same box
    in the same photo; a near-duplicate of a rejected face (cosine >=
    reject_threshold); looking at least as much like a rejected face as
    like the person's references (cosine >= positive_score)."""
    best: Optional[tuple[float, dict]] = None
    for rejection in rejections:
        score = _cosine_similarity(embedding, rejection["embedding"])
        if best is None or score > best[0]:
            best = (score, rejection)
        if rejection["photo_id"] == face["photo_id"] and people.box_iou(face, rejection) >= people.REJECTION_MATCH_IOU:
            return "same box as a rejected face", rejection["id"], score
    if best is None:
        return None
    score, rejection = best
    if score >= reject_threshold:
        return "near-duplicate of a rejected face", rejection["id"], score
    if score >= positive_score:
        return "closer to a rejected face than to the reference", rejection["id"], score
    return None


def _pick_person(
    face: dict,
    embedding,
    ranked: list[tuple[str, float]],
    threshold: float,
    rejections: dict[str, list[dict]],
    reject_threshold: float,
) -> tuple[Optional[str], float, list[tuple[str, float, tuple[str, str, float]]]]:
    """The matching rule, shared with face_recheck.py: the best person at or
    above `threshold` not ruled out by one of their rejected faces
    (face_rejections). A veto falls through to the runner-up: "not Alice"
    doesn't say "not Bob". Returns (person id or None, score, vetoes), a veto
    being (person id, score, _veto_reason's result)."""
    vetoes = []
    for person_id, score in ranked:
        if score < threshold:
            break
        veto = _veto_reason(face, embedding, score, rejections.get(person_id, []), reject_threshold)
        if veto is None:
            return person_id, score, vetoes
        vetoes.append((person_id, score, veto))
    return None, 0.0, vetoes


def _photos_with_tagged_faces() -> list[str]:
    """Distinct ids of every photo with at least one tagged face (manual
    or auto) -- read *before* _redetect_all_faces's storage.replace_faces
    calls wipe every photo's faces (tags included), the only way to know
    afterward which photos' "who's in this photo" facts just changed, so
    enrich.enrich_description can be regenerated for them. Mirrors
    people.delete_individual's own "read affected photo ids before the
    bulk clear" pattern, just scoped to the whole library instead of one
    individual."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT photo_id FROM faces WHERE person_id IS NOT NULL AND kind = 'person'"
        ).fetchall()
        return [row["photo_id"] for row in rows]


def _list_photos() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT id, filename FROM photos WHERE media_kind <> 'video'").fetchall()
        return [dict(row) for row in rows]


def _redetect_photo_faces(photo: dict) -> Optional[int]:
    """full=True's per-photo redetect step: re-runs face_detection.
    detect_faces against the *current* LUMINARY_FACE_DETECTION_THRESHOLD/
    LUMINARY_FACE_MIN_SIZE for one already-indexed photo and replaces its
    stored faces with the result (storage.replace_faces). Same EXIF-
    transpose-then-RGB decode as people.crop_face_thumbnail/sync.py's own
    detection step -- detect_faces's box coordinates are only meaningful
    in that same pixel space.

    storage.replace_faces deletes every one of this photo's existing face
    rows first, manual or auto tags included, before inserting the fresh
    ones -- same already-accepted "re-detection also wipes tags" behavior
    sync.py's own content-change path has (see its module docstring). This
    is the entire point of a full refresh: a box detected under the old
    sensitivity is stale, and a tag pointing at it is exactly as stale.

    Returns how many faces were (re)detected, or None if the original
    couldn't be read/decoded this time -- in that case this photo's
    *existing* faces are left completely alone (storage.replace_faces is
    never called) rather than wiped with nothing to replace them, since
    "detection didn't run" must not look the same as "detection ran and
    found zero faces". Best-effort, same shape as sync.py's own per-file
    error handling: logged, never fails the whole refresh.

    Also sets `photos.face_detection_done = TRUE` once the redetected
    boxes are safely stored -- this is the other place (besides sync.py's
    own pipeline) face detection can run for a photo, and sync.py's
    incremental backfill (_sync_one_file's needs_florence) relies on this
    flag being set wherever detection actually succeeds, not just there."""
    try:
        original_bytes = storage.read_original_bytes(photo)
    except Exception:
        logger.warning("Could not read original for photo %s while redetecting faces", photo["id"], exc_info=True)
        return None
    if not original_bytes:
        return None

    try:
        with Image.open(io.BytesIO(original_bytes)) as raw_image:
            with ImageOps.exif_transpose(raw_image) as transposed:
                image = transposed.convert("RGB")
    except Exception:
        logger.warning("Could not decode original for photo %s while redetecting faces", photo["id"], exc_info=True)
        return None

    boxes = face_detection.detect_faces(image)
    # Humans only: the redetect re-runs MTCNN, so it must not wipe pet
    # boxes/tags it knows nothing about.
    storage.replace_faces(photo["id"], boxes, kinds=["person"])
    with get_connection() as conn:
        conn.execute("UPDATE photos SET face_detection_done = TRUE WHERE id = %s", (photo["id"],))
        conn.commit()
    return len(boxes)


def _candidate_faces(kind: str = "person") -> list[dict]:
    """Every currently-untagged detected face, library-wide -- what this
    run will try to match. See storage.replace_faces for why a photo whose
    content changes produces fresh untagged candidates here too (its old
    tags, manual or auto, don't survive re-detection)."""
    with get_connection() as conn:
        # One kind at a time: a pet box embedded by the face model (or a
        # face by the pet model) would be matched against the wrong
        # references. `kind` rides along so the crop gets a pet's margin.
        rows = conn.execute(
            "SELECT id, photo_id, x1, y1, x2, y2, kind, embedding, embedding_model FROM faces "
            "WHERE person_id IS NULL AND kind = %s",
            (kind,),
        ).fetchall()
        return [dict(row) for row in rows]


def _individual_names() -> dict[str, str]:
    """id -> name for every catalogued individual -- purely for making log
    lines human-readable (filenames/names, not UUIDs an operator would
    have to go look up by hand to debug a "why didn't this match"
    question). Never used for matching itself, only logging."""
    with get_connection() as conn:
        rows = conn.execute("SELECT id, name FROM individuals").fetchall()
        return {row["id"]: row["name"] for row in rows}


def _process_photo_faces(
    photo_id: str,
    faces: list[dict],
    references: dict[str, list[float]],
    threshold: float,
    individual_names: dict[str, str],
    rejections: Optional[dict[str, list[dict]]] = None,
    reject_threshold: float = 0.7,
    kind: str = "person",
    reference_matrix: Optional[tuple[list[str], np.ndarray]] = None,
) -> tuple[int, Optional[tuple[float, str, str, str]]]:
    """Runs on the executor thread: reads `photo_id`'s original once (even
    if it has several candidate faces), then embeds+matches each face in
    `faces` against `references`. Returns (how many got auto-tagged, the
    best-scoring *unmatched* candidate seen here as (score, person_id,
    face_id, photo_filename), or None if every face here matched or had no
    reference to compare against) -- _run_refresh aggregates the latter
    across every photo so it can log the single closest near-miss when a
    whole run matches nothing, which is the only real diagnostic for "is
    the threshold wrong, or is nothing even close". `photo_filename` (and
    `individual_names`, used only for the debug line below) are there so
    that log line names things an operator can actually go look at --
    filenames and individual names, not photo_id/person_id/face_id UUIDs.

    Best-effort like sync.py's own thumbnailing/captioning: a photo whose
    original can't be read, or a face whose crop can't be decoded, is
    skipped (logged), never fails the whole run."""
    with get_connection() as conn:
        photo = conn.execute("SELECT filename FROM photos WHERE id = %s", (photo_id,)).fetchone()
    if not photo:
        return 0, None  # deleted since the candidate list was built
    photo_filename = photo["filename"]

    # The original is read lazily, at most once: a face whose embedding is
    # cached (faces.embedding) needs it only if it turns out to match, to
    # crop the thumbnail that gets stored with the tag. That is the whole
    # point of the cache -- an unmatched face costs no I/O on later runs.
    original_state: dict = {}

    def original() -> Optional[bytes]:
        if "bytes" not in original_state:
            try:
                original_state["bytes"] = storage.read_original_bytes(dict(photo))
            except Exception:
                logger.warning(
                    "Could not read original for photo %s from the photos backend", photo_id, exc_info=True
                )
                original_state["bytes"] = None
        return original_state["bytes"]

    ids, matrix = reference_matrix if reference_matrix is not None else _reference_matrix(references)
    embedder_id = _embedder_id(kind)
    new_embeddings: list[tuple[bytes, str, str]] = []

    matched = 0
    best_unmatched: Optional[tuple[float, str, str, str]] = None
    for face in faces:
        thumbnail: Optional[bytes] = None
        embedding = _cached_embedding(face, embedder_id)
        if embedding is None:
            original_bytes = original()
            if not original_bytes:
                continue
            thumbnail = people.crop_face_thumbnail(original_bytes, face)
            if not thumbnail:
                continue
            try:
                image = Image.open(io.BytesIO(thumbnail))
            except Exception:
                logger.warning("Could not decode a cropped candidate face; skipping it", exc_info=True)
                continue
            embedding = np.asarray(_embed_for(kind, image), dtype=np.float32)
            new_embeddings.append((embedding.tobytes(), embedder_id, face["id"]))

        ranked = _rank_references(embedding, ids, matrix)

        best_person_id, best_score, vetoes = _pick_person(
            face, embedding, ranked, threshold, rejections or {}, reject_threshold
        )
        vetoed = bool(vetoes)
        for person_id, score, (reason, rejection_id, veto_score) in vetoes:
            logger.info(
                "Candidate face %s in %s not tagged as %s (scored %.4f): %s (%.4f)",
                face["id"],
                photo_filename,
                individual_names.get(person_id, person_id),
                score,
                reason,
                veto_score,
            )
            with get_connection() as conn:
                conn.execute(
                    "UPDATE face_rejections SET last_vetoed_score = %s, last_vetoed_at = now() WHERE id = %s",
                    (veto_score, rejection_id),
                )
                conn.commit()

        matched_here = best_person_id is not None
        if not matched_here and ranked:
            top_person_id, top_score = ranked[0]
        else:
            top_person_id, top_score = best_person_id, best_score

        logger.debug(
            "Candidate face %s in %s: best match %s scored %.4f (threshold %.4f)",
            face["id"],
            photo_filename,
            individual_names.get(top_person_id, top_person_id) if top_person_id else None,
            top_score,
            threshold,
        )

        if not matched_here:
            # A vetoed candidate was above threshold, so it isn't a "lower
            # the threshold" near-miss; only genuinely-under ones are.
            if top_person_id is not None and not vetoed and (best_unmatched is None or top_score > best_unmatched[0]):
                best_unmatched = (top_score, top_person_id, face["id"], photo_filename)
            continue

        if thumbnail is None:
            original_bytes = original()
            thumbnail = people.crop_face_thumbnail(original_bytes, face) if original_bytes else None
            if not thumbnail:
                continue

        # The `AND person_id IS NULL` guard (and checking rowcount rather
        # than assuming success) means a face tagged by something else
        # between _candidate_faces() building the list and now is left
        # alone -- invariant 1 in this module's docstring, enforced at the
        # write itself rather than trusted from the earlier read.
        with get_connection() as conn:
            cursor = conn.execute(
                "UPDATE faces SET person_id = %s, thumbnail = %s, tag_source = 'auto', match_confidence = %s "
                "WHERE id = %s AND person_id IS NULL",
                (best_person_id, thumbnail, best_score, face["id"]),
            )
            if cursor.rowcount > 0:
                conn.execute(
                    "UPDATE individuals SET representative_thumbnail = %s WHERE id = %s",
                    (thumbnail, best_person_id),
                )
                matched += 1
            conn.commit()

    if new_embeddings:
        # Persist what this pass embedded, matched or not (the cache).
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.executemany(
                    "UPDATE faces SET embedding = %s, embedding_model = %s WHERE id = %s", new_embeddings
                )
            conn.commit()

    if matched:
        # "Who's in this photo" changed -- regenerate photos.description
        # (enrich.py), same as a manual tag_face does, once per photo
        # rather than once per face matched in it (enrich_description
        # already reads every tagged individual for a photo in one query).
        enrich.enrich_description(photo_id)

    return matched, best_unmatched


class _RefreshProgress:
    """Same shape/locking as sync.py's _SyncProgress -- see its docstrings
    for the reasoning (atomic try_start() so a caller polling status right
    after POST /api/faces/refresh can't observe a stale terminal status
    from a previous run)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {
            "status": "idle",
            "processed": 0,
            "total": 0,
            "matched": 0,
            "kept": 0,
            "moved": 0,
            "removed": 0,
            "skipped": 0,
            "error": None,
            "full": False,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def try_start(self, full: bool = False) -> bool:
        with self._lock:
            if self._state["status"] == "running":
                return False
            self._state = {
                "status": "running",
                "processed": 0,
                "total": 0,
                "matched": 0,
                "kept": 0,
                "moved": 0,
                "removed": 0,
                "skipped": 0,
                "error": None,
                # Recorded (not just passed through locally) so a caller
                # polling status -- including one that wasn't the caller that
                # started this run, e.g. the frontend resuming after a page
                # reload, or sync.py's own post-sync trigger's run being
                # polled from the management page -- can tell which of the
                # two very differently-scoped operations is actually in
                # flight, rather than assuming based on who it thinks last
                # clicked a button.
                "full": full,
            }
            return True

    def set_total(self, total: int) -> None:
        with self._lock:
            self._state["total"] = total

    def record_recheck(self, outcome: str) -> None:
        """One automatic tag re-checked (face_recheck.recheck)."""
        with self._lock:
            self._state[outcome] += 1

    def reset(self) -> None:
        """For tests -- see conftest.py's `client` fixture, which resets
        this module-level singleton between tests the same way it already
        does for sync.progress (DB truncation alone doesn't touch
        in-memory state)."""
        with self._lock:
            self._state = {
                "status": "idle",
                "processed": 0,
                "total": 0,
                "matched": 0,
                "kept": 0,
                "moved": 0,
                "removed": 0,
                "skipped": 0,
                "error": None,
                "full": False,
            }

    def record(self, count: int) -> None:
        """Increments `processed` by `count` candidate faces at once -- a
        whole photo's worth, since a photo (not a single face) is this
        module's unit of concurrency (see _run_refresh), unlike sync.py's
        per-item record()."""
        with self._lock:
            self._state["processed"] += count

    def finish(self, matched: int) -> None:
        with self._lock:
            self._state["status"] = "completed"
            self._state["matched"] = matched
            jobs.release(jobs.FACES)

    def fail(self, error: str) -> None:
        with self._lock:
            self._state["status"] = "error"
            self._state["error"] = error
            jobs.release(jobs.FACES)

    def cancel(self) -> None:
        with self._lock:
            self._state["status"] = "cancelled"
            jobs.release(jobs.FACES)


progress = _RefreshProgress()
_thread: Optional[threading.Thread] = None


def start_refresh(full: bool = False) -> dict:
    """Kick off a background refresh in its own thread/event loop if one
    isn't already running -- same rationale and shape as sync.start_sync()
    (decoupled from the API's own request-handling loop, try_start() flips
    to "running" synchronously before this returns). Returns the current
    status snapshot either way.

    `full` picks which of this module's two callers is asking -- see the
    module docstring's "two callers ask for different scopes" section.
    Default `False` (sync.py's post-sync trigger: incremental, only
    still-untagged faces); routers/faces.py's button passes `True`
    (re-detect every photo's faces against the current detection
    settings first -- discarding every existing tag, manual or auto,
    along with the stale boxes -- then re-match the whole library)."""
    global _thread
    jobs.try_claim(jobs.FACES)  # raises jobs.JobBusy if any job is running
    progress.try_start(full=full)
    logger.info("Starting face refresh (full=%s)", full)
    _thread = jobs.run_in_thread(jobs.FACES, lambda: _run_refresh(full=full))
    return progress.snapshot()


async def _run_refresh(full: bool = False) -> None:
    loop = asyncio.get_running_loop()

    if full:
        # Fail before touching any photo, not partway through after some
        # faces have already been wiped with nothing to replace them --
        # see face_detection.ensure_configured()'s docstring.
        try:
            await loop.run_in_executor(_executor, face_detection.ensure_configured)
        except face_detection.FaceDetectionNotConfigured as exc:
            progress.fail(str(exc))
            return
        except Exception as exc:
            logger.exception("Refresh faces failed loading the face detection model for a full refresh")
            progress.fail(str(exc))
            return

        try:
            affected_photo_ids = await loop.run_in_executor(_executor, _photos_with_tagged_faces)
            photos = await loop.run_in_executor(_executor, _list_photos)
        except Exception as exc:
            logger.exception("Refresh faces failed listing photos for a full refresh")
            progress.fail(str(exc))
            return

        redetect_semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
        redetected_photos = 0
        redetected_faces = 0

        async def redetect(photo: dict) -> None:
            nonlocal redetected_photos, redetected_faces
            async with redetect_semaphore:
                if jobs.cancelled():
                    return
                count = await loop.run_in_executor(_executor, _redetect_photo_faces, photo)
            if count is not None:
                redetected_photos += 1
                redetected_faces += count

        try:
            await asyncio.gather(*(redetect(photo) for photo in photos))
        except Exception as exc:
            logger.exception("Refresh faces failed redetecting faces for a full refresh")
            progress.fail(str(exc))
            return

        if jobs.cancelled():
            # Photos not reached keep their existing faces/tags; those
            # already redetected are done (their tags were discarded).
            logger.info("Full face refresh cancelled after re-detecting %d of %d photo(s)", redetected_photos, len(photos))
            progress.cancel()
            return

        logger.info(
            "Full refresh: re-detected faces for %d of %d photo(s) (%d face(s) total) against the current "
            "detection settings -- every tag in the library, manual or auto, was discarded along with the "
            "old boxes; individuals need at least one face re-tagged before matching can find anything",
            redetected_photos,
            len(photos),
            redetected_faces,
        )
        for photo_id in affected_photo_ids:
            await loop.run_in_executor(_executor, enrich.enrich_description, photo_id)

    # Automatic tags are re-judged first (face_recheck.py), so what manual
    # corrections taught since the last run reaches the tags already there.
    # A full refresh has just discarded every tag, so it has none to check.
    if not full:
        from . import face_recheck  # imports this module

        try:
            await loop.run_in_executor(_executor, face_recheck.recheck, True, progress)
        except FaceRecognitionNotConfigured as exc:
            progress.fail(str(exc))
            return
        except Exception as exc:
            logger.exception("Refresh faces failed re-checking automatic tags")
            progress.fail(str(exc))
            return
        if jobs.cancelled():
            progress.cancel()
            return

    try:
        await loop.run_in_executor(_executor, _backfill_missing_reference_thumbnails)
        await loop.run_in_executor(_executor, _repair_previews)
        individual_names = await loop.run_in_executor(_executor, _individual_names)

        # One plan per kind: its references, its untagged candidates and its
        # rejections, all embedded by that kind's own model.
        plans: dict[str, tuple[dict, list[dict], dict]] = {}
        for kind in KINDS:
            try:
                references = await loop.run_in_executor(_executor, _reference_embeddings, kind)
                candidates = await loop.run_in_executor(_executor, _candidate_faces, kind)
                rejections = await loop.run_in_executor(_executor, _rejection_embeddings, kind)
            except pet_embedding.PetRecognitionNotConfigured as exc:
                # Pets are optional: a missing pet model costs the pets
                # this run, never the human matching.
                logger.warning("Refresh faces: skipping pets: %s", exc)
                continue
            plans[kind] = (references, candidates, rejections)
        progress.set_total(sum(len(candidates) for _, candidates, _ in plans.values()))
    except FaceRecognitionNotConfigured as exc:
        progress.fail(str(exc))
        return
    except Exception as exc:
        logger.exception("Refresh faces failed building reference embeddings")
        progress.fail(str(exc))
        return

    try:
        total_matched = 0
        total_candidates = 0
        for kind, (references, candidates, rejections) in plans.items():
            total_candidates += len(candidates)
            if not references:
                # total is already set above (e.g. a full refresh may have
                # just redetected plenty of faces) even though there's
                # nothing yet to match them against -- matched=0 here is a
                # real, accurate result, not "returned before doing anything".
                if kind == "pet":
                    logger.info("Refresh faces: no pets have a manually tagged box yet -- nothing to match against")
                else:
                    logger.info(
                        "Refresh faces: no individuals have a manually tagged face yet -- nothing to match against"
                    )
                continue

            matched = await _match_kind(loop, kind, references, candidates, rejections, individual_names)
            total_matched += matched
            if jobs.cancelled():
                logger.info("Refresh faces cancelled: %d matched before stopping", total_matched)
                progress.cancel()
                return

        progress.finish(total_matched)
        logger.info("Refresh faces completed: %d matched of %d candidate face(s)", total_matched, total_candidates)
    except Exception as exc:
        logger.exception("Refresh faces failed")
        progress.fail(str(exc))


async def _match_kind(
    loop: asyncio.AbstractEventLoop,
    kind: str,
    references: dict[str, list[float]],
    candidates: list[dict],
    rejections: dict[str, list[dict]],
    individual_names: dict[str, str],
) -> int:
    """One kind's matching pass: every untagged candidate of that `kind`
    against that kind's references, in per-photo batches on the executor.
    Returns how many got auto-tagged. A photo with both a person and a pet
    candidate is read once per pass -- accepted, to keep the two models and
    thresholds from ever meeting in one code path."""
    by_photo: dict[str, list[dict]] = {}
    for face in candidates:
        by_photo.setdefault(face["photo_id"], []).append(face)

    threshold = _match_threshold(kind)
    reject_threshold = _reject_threshold(kind)
    total_matched = 0
    global_best_unmatched: Optional[tuple[float, str, str, str]] = None
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)
    reference_matrix = _reference_matrix(references)

    async def handle(photo_id: str, faces: list[dict]) -> None:
        nonlocal total_matched, global_best_unmatched
        async with semaphore:
            if jobs.cancelled():
                return
            matched, best_unmatched = await loop.run_in_executor(
                _executor,
                _process_photo_faces,
                photo_id,
                faces,
                references,
                threshold,
                individual_names,
                rejections,
                reject_threshold,
                kind,
                reference_matrix,
            )
        total_matched += matched
        is_new_best = global_best_unmatched is None or (
            best_unmatched is not None and best_unmatched[0] > global_best_unmatched[0]
        )
        if best_unmatched is not None and is_new_best:
            global_best_unmatched = best_unmatched
        progress.record(len(faces))

    await asyncio.gather(*(handle(photo_id, faces) for photo_id, faces in by_photo.items()))

    # The single most actionable diagnostic when a run matches nothing:
    # whether the closest candidate was "close but just under threshold"
    # (tune the threshold down) or nowhere close (a real non-match, or
    # something else is wrong) -- logged at INFO, same level as the
    # completion line, so it's visible without flipping LUMINARY_LOG_LEVEL
    # to DEBUG for the per-face scores logged inside _process_photo_faces.
    # Names the photo filename and individual *name*, not just UUIDs -- an
    # operator debugging "why didn't this match" needs to actually go look
    # at the photo and the individual, not resolve two ids by hand first.
    if total_matched == 0 and global_best_unmatched is not None and not jobs.cancelled():
        score, person_id, face_id, photo_filename = global_best_unmatched
        individual_name = individual_names.get(person_id, person_id)
        logger.info(
            "Refresh faces: closest unmatched candidate (face %s in %s) scored %.4f against individual "
            "%s (threshold %.4f) -- if that's really the same one, lower %s",
            face_id,
            photo_filename,
            score,
            individual_name,
            threshold,
            _threshold_variable(kind),
        )
    return total_matched
