"""Background reconciliation between the configured photos backend and the
Postgres index: inserts rows for new files, updates rows whose file changed,
and deletes rows for files no longer present. This only ever reads from the
backend (fs.find/fs.info/fs.open in "rb" mode) -- "deleted" here means the
SQLite row is removed because the file is gone, never the reverse. Runs as
an asyncio task so it doesn't block the API, fanning individual files out
across a thread pool (fsspec backends -- local, SMB, S3, etc. -- are
synchronous) so slow, network-bound backends don't serialize one file at a
time.

A full reprocess of every file (re-reading, re-thumbnailing, re-captioning)
only happens for a file that's new or whose size changed. A file whose
content is unchanged but is missing a derived field -- most commonly
`vlm_description`, on a library that was indexed before Florence-2 chat was
configured -- gets that field backfilled without redoing the rest; see
_sync_one_file's docstring. This is what makes a repeat "Refresh" cheap:
there's no separate "full" vs. "incremental" sync, just this single
reconciliation, which degrades gracefully to doing only as much work as a
given file actually needs.

Each inserted/updated file also gets a `vlm_description` (chat.caption_image
-- Florence-2's raw caption, not the description shown in the UI, see
below) and its faces detected (face_detection.detect_faces, facenet-
pytorch's MTCNN -- see that module's docstring for why a purpose-built
face detector replaced an earlier Florence-2 <OD> approach -- stored
one-to-many in the `faces` table via storage.replace_faces). A dedicated
`photos.face_detection_done` boolean is the signal for "has this photo's
Florence-2 caption + face detection pipeline already run (and succeeded)
at all" -- see _run_florence_pipeline for the ordering that makes setting
it reliable (faces are always written *before* `face_detection_done`/
`vlm_description`, never after), and _sync_one_file's docstring for how
that combines with the backfill behavior above. It's also set by
recognition.py's full-refresh redetect (_redetect_photo_faces), the other
place face detection can run for a photo outside this module's own
pipeline.

Once `vlm_description` is written, _run_florence_pipeline also calls
enrich.enrich_description(photo_id) -- `photos.description`, the text
actually shown in the UI, is a *separate*, LLM-composed rewrite of
`vlm_description` plus whatever individuals/location/filename facts are
available, not Florence-2's raw caption. See enrich.py's module docstring
for the full list of places that call it (a sync here is only one of
several -- tagging/untagging/deleting an individual elsewhere also
changes "who's in this photo" and re-triggers it).

Whenever a file's GPS coordinates are (re)extracted from EXIF (i.e.
whenever `content_changed`, same as latitude/longitude themselves --
_describe_location, geocode.py), they're also reverse-geocoded into
`location_name`, a short human-readable place description (e.g. "Boone,
North Carolina" or "Grandfather Mountain State Park, Blowing Rock, North
Carolina") stored alongside the raw coordinates. Best-effort like
vlm_description/face detection above: a lookup failure (network, timeout,
unconfigured) is logged and leaves `location_name` NULL rather than
failing the sync. There's no backfill pass for this one, unlike
vlm_description/thumbnail -- it piggybacks on latitude/longitude's own
re-extraction, which itself only happens on a genuine content change, not
on every sync of an unchanged file.

Face matching is not chained from here: the worker (worker.py) runs it as
the step after sync, in the default chain.
"""

import asyncio
import functools
import contextlib
import io
import logging
import mimetypes
import os.path
import shutil
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Optional

from PIL import Image, ImageOps

from . import (
    chat,
    enrich,
    face_detection,
    geocode,
    jobs,
    perceptual,
    pet_detection,
    storage,
    trips,
    video,
)
from .config import (
    get_index_live_photo_videos,
    get_index_videos,
    get_max_concurrency,
    get_pet_detection_enabled,
    get_video_concurrency,
    get_video_max_probe_bytes,
    redact_uri,
)
from .database import get_connection, repair_representative_thumbnails
from .storage import THUMBNAIL_SIZE, _extract_exif, _fs_and_root

logger = logging.getLogger(__name__)

# Read once at import time -- see config.get_max_concurrency()'s docstring
# for why this isn't re-read per sync run the way other LUMINARY_* settings
# are read lazily elsewhere in this app.
MAX_CONCURRENCY = get_max_concurrency()

IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
}

# Movies (docs/video-support.md). ffprobe/ffmpeg need a seekable local file,
# and each probe may be a multi-GB temp copy, so far fewer run at once than
# the image workers above. Read once at import, like MAX_CONCURRENCY.
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi"}
_VIDEO_CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}
# Image formats that can hold several frames; only these are checked for
# animation (a multi-image HEIC, say, is not a moving picture).
_ANIMATABLE_FORMATS = {"GIF", "WEBP", "PNG", "APNG"}
_video_slots = threading.BoundedSemaphore(get_video_concurrency())

_executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY)


def select_media_paths(all_paths: list[str]) -> list[str]:
    """The discovered files sync indexes: images, plus (unless switched off)
    movies. A `.mov` that is the companion clip of a Live Photo -- a
    same-stem image in the same directory -- is left out unless
    LUMINARY_INDEX_LIVE_PHOTO_VIDEOS is set: it would otherwise appear as a
    second tile next to its still."""
    index_videos = get_index_videos()
    keep_live_clips = get_index_live_photo_videos()
    image_stems = set()
    if index_videos and not keep_live_clips:
        for path in all_paths:
            stem, extension = os.path.splitext(path)
            if extension.lower() in IMAGE_EXTENSIONS:
                image_stems.add(stem.lower())

    selected = []
    for path in all_paths:
        stem, extension = os.path.splitext(path)
        extension = extension.lower()
        if extension in IMAGE_EXTENSIONS:
            selected.append(path)
        elif index_videos and extension in VIDEO_EXTENSIONS:
            if extension == ".mov" and stem.lower() in image_stems:
                logger.info("%s: skipping the video half of a Live Photo", path)
                continue
            selected.append(path)
    return selected


class _SyncProgress:
    def __init__(self):
        self._lock = threading.Lock()
        self._state = {
            "status": "idle",
            "processed": 0,
            "total": 0,
            "inserted": 0,
            "updated": 0,
            "deleted": 0,
            "failed": 0,
            "error": None,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def try_start(self) -> bool:
        """Atomically transition to "running" if not already running, in a
        single locked step. Returns True if this call won the transition
        (the caller should start the background thread), False if a sync is
        already in flight. This has to happen synchronously, on the calling
        thread, before start_sync() returns -- otherwise a caller that polls
        status immediately after POST /sync can still read the *previous*
        run's terminal status and wrongly conclude the new sync is already
        done, while it keeps running unobserved in the background."""
        with self._lock:
            if self._state["status"] == "running":
                return False
            self._state = {
                "status": "running",
                "processed": 0,
                "total": 0,
                "inserted": 0,
                "updated": 0,
                "deleted": 0,
                "failed": 0,
                "error": None,
            }
            return True

    def set_total(self, total: int) -> None:
        with self._lock:
            self._state["total"] = total

    def record(self, outcome: str) -> None:
        with self._lock:
            self._state["processed"] += 1
            if outcome in ("inserted", "updated", "failed"):
                self._state[outcome] += 1

    def finish(self, deleted: int) -> None:
        with self._lock:
            self._state["status"] = "completed"
            self._state["deleted"] = deleted
            jobs.release(jobs.SYNC)

    def fail(self, error: str) -> None:
        with self._lock:
            self._state["status"] = "error"
            self._state["error"] = error
            jobs.release(jobs.SYNC)

    def cancel(self) -> None:
        with self._lock:
            self._state["status"] = "cancelled"
            jobs.release(jobs.SYNC)

    def reset(self) -> None:
        with self._lock:
            self._state = {
                "status": "idle",
                "processed": 0,
                "total": 0,
                "inserted": 0,
                "updated": 0,
                "deleted": 0,
                "failed": 0,
                "error": None,
            }


progress = _SyncProgress()
_thread: Optional[threading.Thread] = None


def start_sync() -> dict:
    """Kick off a background reconciliation in its own thread (with its own
    event loop) if one isn't already running. Deliberately decoupled from
    the API's request-handling event loop: an `asyncio.create_task()` there
    would only make progress while that loop happens to be ticking (fine
    under a real ASGI server driving continuous traffic, but not guaranteed
    in general -- e.g. it stalls indefinitely under FastAPI's TestClient
    between requests). A dedicated thread keeps the job progressing
    regardless. `progress.try_start()` flips status to "running" atomically
    and synchronously, before this function returns, so a caller that polls
    status right after this can't observe a stale terminal status left over
    from a previous run. Returns the current status snapshot either way;
    calling this while a sync is in flight just reports on it rather than
    starting a second one."""
    global _thread
    jobs.try_claim(jobs.SYNC)  # raises jobs.JobBusy if any job is running
    progress.try_start()
    logger.info("Starting photo sync")
    _thread = jobs.run_in_thread(jobs.SYNC, _run_sync)
    return progress.snapshot()


def _load_existing() -> dict:
    # has_thumbnail is a boolean derived in SQL rather than pulling the
    # actual thumbnail BLOB (which can be tens of KB each) into memory for
    # every row up front just to check presence -- this dict is held for
    # the whole sync, so across a large library that blob weight would add
    # up fast for no reason. face_detection_done is a real stored column
    # (see database.py's init_db()), not a derived boolean.
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, size_bytes, face_detection_done, checksum,
                   (thumbnail IS NOT NULL) AS has_thumbnail,
                   (created_at IS NOT NULL) AS has_created_at
            FROM photos
            """
        ).fetchall()
        return {row["filename"]: dict(row) for row in rows}


def _sync_one_file(fs, path: str, relative_path: str, existing_row: Optional[dict]) -> str:
    """Reconcile a single discovered file against its DB row (if any).
    Returns "unchanged", "inserted", or "updated".

    "Unchanged" -- skip entirely, no file open, no thumbnail/caption/face/
    checksum work -- is the fast path a repeat sync of a large,
    mostly-static library should hit for nearly every file: it requires
    both that size matches the DB row (the file's content presumably
    hasn't changed) *and* that its thumbnail/vlm_description/checksum are
    already populated. A full reprocess (clearing and recomputing
    everything) only happens for a genuinely new or changed file. A file
    whose content is unchanged but is missing a derived field -- e.g.
    indexed before `vlm_description`/`checksum` existed, or before
    Florence-2 chat was configured, or the thumbnail failed on a transient
    read error -- gets a narrower "backfill": the image is opened once,
    but each piece of work (thumbnailing, captioning+face-detection,
    checksumming) only runs for the field that's actually missing, so e.g.
    adding captions to an already-thumbnailed library doesn't redundantly
    re-thumbnail every photo, and a library sync without Florence-2
    configured doesn't re-open every file every time just to confirm
    there's still no caption. `checksum` (storage.compute_checksum, a
    SHA-256 of the raw bytes) is read via its own full pass over the file
    independent of the image-decode step, since it isn't actually an image
    operation -- a corrupt/undecodable file can still get a checksum even
    when its thumbnail/dimensions can't be extracted.

    `photos.face_detection_done` is the signal for "has face detection
    already run" for this photo -- see _run_florence_pipeline, which is
    what this function defers to for the caption+faces work, for why
    that's safe: faces are always stored before `face_detection_done` is
    set, never after.
    """
    info = storage.retry_transient(fs.info, path)
    size = info.get("size") or 0

    if os.path.splitext(relative_path)[1].lower() in VIDEO_EXTENSIONS:
        return _sync_one_video(fs, path, relative_path, existing_row, info, size)

    content_changed = not existing_row or existing_row["size_bytes"] != size
    needs_thumbnail = content_changed or not existing_row["has_thumbnail"]
    needs_florence = content_changed or not existing_row["face_detection_done"]
    needs_checksum = content_changed or not existing_row["checksum"]
    # No thumbnail on an unchanged file means it has never been decoded
    # successfully (e.g. a HEIC indexed before a decoder for it existed),
    # so its EXIF date/GPS were never read either -- re-read them along
    # with the thumbnail instead of leaving them at index-time/NULL forever.
    needs_exif = needs_thumbnail
    # A row with no date gets another look on every sync: its embedded
    # metadata first, then the file's modification time. A file
    # that has neither stays NULL -- the index time is never used.
    needs_date = content_changed or not existing_row["has_created_at"]

    # Logged for every discovered file, not just changed ones, so a repeat
    # "Refresh" is auditable file-by-file -- which of the three outcomes
    # below this file got, and why, rather than only the aggregate
    # inserted/updated/deleted counts _run_sync already logs once per run.
    # Uses `path` (the full path on the backend), not just `relative_path`
    # (relative to the photos root), so the line identifies the file
    # unambiguously even for one sitting directly at the photos root with
    # no subdirectory of its own.
    if not existing_row:
        logger.info("%s: new file -- inserting", path)
    elif content_changed:
        logger.info(
            "%s: change detected -- file content changed (%d -> %d bytes); metadata, thumbnail, and faces "
            "will be recomputed",
            path,
            existing_row["size_bytes"],
            size,
        )
    elif needs_thumbnail or needs_florence or needs_checksum or needs_date:
        missing = []
        if needs_thumbnail:
            missing.append("thumbnail")
        if needs_florence:
            missing.append("caption/face detection")
        if needs_checksum:
            missing.append("checksum")
        if needs_date:
            missing.append("date")
        logger.info("%s: no content change, but backfilling missing %s", path, " and ".join(missing))
    else:
        logger.debug("%s: no change detected", path)

    if (
        existing_row
        and not content_changed
        and not needs_thumbnail
        and not needs_florence
        and not needs_checksum
        and not needs_date
    ):
        return "unchanged"

    fields: dict = {}
    if content_changed:
        # The file's bytes are new/different -- any derived data on record
        # was computed from the *old* content (or doesn't exist yet), so it
        # must be cleared up front and only kept if recomputing it below
        # actually succeeds, rather than left pointing at stale content.
        # `face_detection_done` cleared here is what makes `needs_florence`
        # above correctly re-trigger on the *next* sync if the pipeline
        # below doesn't get to run or doesn't finish (its own
        # faces-before-face_detection_done ordering is what keeps that
        # promise even when it does run) -- old faces for this photo get
        # cleared by that pipeline itself, not here. `vlm_description`/
        # `description` (the separate, LLM-composed rewrite -- see
        # enrich.py) are cleared alongside it for the same reason: they
        # were built from the *old* content/faces, which no longer apply
        # to this changed content either.
        fields.update(
            width=None,
            height=None,
            created_at=None,
            latitude=None,
            longitude=None,
            **geocode.location_fields(None),
            thumbnail=None,
            vlm_description=None,
            description=None,
            face_detection_done=False,
            pet_detection_done=False,
            checksum=None,
            phash=None,
            phash_done=False,
            geocode_done=False,
        )

    if needs_checksum:
        # Independent of the image-decode block below: a checksum is a
        # hash of the raw bytes, not something that requires the file to
        # be a decodable image, so it's computed (and can succeed/fail)
        # on its own rather than being folded into that try/except.
        fields["checksum"] = _compute_checksum(fs, path, relative_path)

    def decode():
        # Re-runnable as a whole (it only overwrites `fields`), so a
        # transient backend error mid-read can simply be retried.
        rgb = None
        with fs.open(path, "rb") as f:
            with Image.open(f) as raw_image:
                # An animated GIF/WebP/APNG is still an image to everything
                # else, but the gallery badges it as a moving picture.
                fields["media_kind"] = (
                    "animated"
                    if raw_image.format in _ANIMATABLE_FORMATS and getattr(raw_image, "is_animated", False)
                    else "image"
                )
                # Camera sensors commonly store pixels in landscape with an
                # EXIF Orientation tag saying how to rotate for display (e.g.
                # a portrait shot held sideways) -- bake that rotation in
                # before reading dimensions or thumbnailing, or portrait
                # photos end up indexed and thumbnailed as landscape.
                with ImageOps.exif_transpose(raw_image) as image:
                    fields["width"], fields["height"] = image.size

                    if content_changed:
                        created_at, latitude, longitude = _extract_exif(raw_image)
                        fields["created_at"] = created_at.isoformat() if created_at else None
                        fields["latitude"] = latitude
                        fields["longitude"] = longitude
                    elif needs_exif:
                        # Backfill only: write what EXIF actually has, and
                        # leave the row's existing values alone otherwise.
                        created_at, latitude, longitude = _extract_exif(raw_image)
                        if created_at is not None:
                            fields["created_at"] = created_at.isoformat()
                        if latitude is not None and longitude is not None:
                            fields["latitude"] = latitude
                            fields["longitude"] = longitude
                    elif needs_date:
                        created_at, _, _ = _extract_exif(raw_image)
                        if created_at is not None:
                            fields["created_at"] = created_at.isoformat()

                    if needs_thumbnail or needs_florence:
                        # .convert("RGB") fully decodes the pixel data into a
                        # new, independent in-memory image, so it stays usable
                        # below after the `with fs.open(...)`/`Image.open(...)`
                        # blocks (and the file handle they own) have closed.
                        rgb = image.convert("RGB")

                    if needs_thumbnail:
                        thumbnail = rgb.copy()
                        thumbnail.thumbnail(THUMBNAIL_SIZE)
                        buffer = io.BytesIO()
                        thumbnail.save(buffer, "JPEG")
                        fields["thumbnail"] = buffer.getvalue()
                        # Hashed from the stored JPEG bytes, exactly what the
                        # startup backfill reads, so both paths agree.
                        fields["phash"] = perceptual.dhash_from_bytes(fields["thumbnail"])
                        fields["phash_done"] = True
        return rgb

    rgb_image = None
    try:
        rgb_image = storage.retry_transient(decode)
    except Exception:
        logger.warning(
            "Could not read/thumbnail %r; indexing metadata only", relative_path, exc_info=True
        )
        rgb_image = None  # don't run florence below against a half-decoded image

    # Nothing embedded in the image gave a date (or the image couldn't be
    # decoded at all): fall back to the file's modification time. Only
    # when the row has no date of its own to keep.
    if needs_date and fields.get("created_at") is None:
        modified_at = storage.file_modified_at(info)
        if modified_at is not None:
            fields["created_at"] = modified_at.isoformat()

    # Reverse-geocoding is a network call to a third-party service (see
    # geocode.py) -- deliberately done here, after the `with fs.open(...)`
    # block above has already closed, rather than while that file handle
    # (and the photos backend connection it may represent, e.g. SMB) is
    # still open. Only attempted when this sync actually (re)extracted GPS
    # coordinates above; independent of whether the thumbnail/image-decode
    # step succeeded, since it only needs the coordinates, not the image.
    if needs_exif and fields.get("latitude") is not None and fields.get("longitude") is not None:
        fields.update(
            geocode.location_fields(_describe_location(fields["latitude"], fields["longitude"], relative_path))
        )

    fields["content_type"] = mimetypes.guess_type(relative_path)[0] or "application/octet-stream"
    fields["size_bytes"] = size

    photo_id = _write_row(existing_row, relative_path, fields)

    # Only now, with the photo row safely in place (vlm_description still
    # NULL/stale-cleared) and a usable decoded image in hand, attempt the
    # caption+face-detection pipeline -- see its docstring for why it
    # writes `vlm_description` last.
    if rgb_image is not None and needs_florence:
        _run_florence_pipeline(photo_id, rgb_image, relative_path)

    return "updated" if existing_row else "inserted"


def _write_row(existing_row: Optional[dict], relative_path: str, fields: dict) -> str:
    """UPDATE the photo's row (or INSERT a new one) from `fields`; returns
    its id."""
    photo_id = existing_row["id"] if existing_row else str(uuid.uuid4())
    with get_connection() as conn:
        if existing_row:
            set_clause = ", ".join(f"{column} = %s" for column in fields)
            conn.execute(
                f"UPDATE photos SET {set_clause} WHERE id = %s",
                (*fields.values(), photo_id),
            )
        else:
            fields["id"] = photo_id
            fields["filename"] = relative_path
            columns = ", ".join(fields)
            placeholders = ", ".join("%s" for _ in fields)
            conn.execute(f"INSERT INTO photos ({columns}) VALUES ({placeholders})", tuple(fields.values()))
        conn.commit()
    return photo_id


@contextlib.contextmanager
def _local_video(fs, path: str, size: int):
    """A local filesystem path ffmpeg can seek in. A local backend is read
    in place; anything else (SMB/S3/HTTP) is copied to a temp file that is
    removed afterwards -- read-only against the backend either way. Yields
    None when the file is too big to copy (LUMINARY_VIDEO_MAX_PROBE_BYTES)."""
    from fsspec.implementations.local import LocalFileSystem

    if isinstance(fs, LocalFileSystem):
        yield path
        return
    if size > get_video_max_probe_bytes():
        yield None
        return

    suffix = os.path.splitext(path)[1]
    handle, temp_path = tempfile.mkstemp(prefix="luminary-video-", suffix=suffix)
    try:
        with os.fdopen(handle, "wb") as out:

            def copy():
                out.seek(0)
                out.truncate()
                with fs.open(path, "rb") as source:
                    shutil.copyfileobj(source, out, 1024 * 1024)

            storage.retry_transient(copy)
        yield temp_path
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp_path)


def _read_video(fs, path: str, relative_path: str, size: int):
    """Best-effort probe + poster of one movie: (VideoInfo, poster image),
    either of which is None when it couldn't be had -- a missing ffmpeg, an
    oversized or corrupt file are logged and the movie is indexed with
    metadata only, never failed."""
    if not video.available():
        logger.warning("ffmpeg/ffprobe not found; indexing %r without a poster or duration", relative_path)
        return None, None
    with _video_slots:
        try:
            with _local_video(fs, path, size) as local_path:
                if local_path is None:
                    logger.warning(
                        "%r is %d bytes, over LUMINARY_VIDEO_MAX_PROBE_BYTES; indexing it without a poster",
                        relative_path,
                        size,
                    )
                    return None, None
                info = video.probe(local_path)
                try:
                    poster = video.poster(local_path, info.duration)
                except video.VideoError:
                    logger.warning("No poster frame for %r", relative_path, exc_info=True)
                    poster = None
                return info, poster
        except Exception:
            logger.warning("Could not read video %r; indexing metadata only", relative_path, exc_info=True)
            return None, None


def _sync_one_video(fs, path: str, relative_path: str, existing_row: Optional[dict], info: dict, size: int) -> str:
    """_sync_one_file for a movie (docs/video-support.md). Same "unchanged"
    fast path and same reconciliation outcomes, but: the thumbnail is a
    poster frame, the date/GPS come from the container, and it is never
    captioned or scanned for faces/pets (those flags are written TRUE so the
    backfills and Full Face Refresh never pick it up)."""
    content_changed = not existing_row or existing_row["size_bytes"] != size
    needs_thumbnail = content_changed or not existing_row["has_thumbnail"]
    needs_checksum = content_changed or not existing_row["checksum"]
    needs_date = content_changed or not existing_row["has_created_at"]

    if not existing_row:
        logger.info("%s: new video -- inserting", path)
    elif content_changed:
        logger.info(
            "%s: video changed (%d -> %d bytes); metadata and poster will be recomputed",
            path,
            existing_row["size_bytes"],
            size,
        )
    elif needs_thumbnail or needs_checksum or needs_date:
        logger.info("%s: no content change, but backfilling missing poster/checksum/date", path)
    else:
        logger.debug("%s: no change detected", path)
    if existing_row and not (content_changed or needs_thumbnail or needs_checksum or needs_date):
        return "unchanged"

    fields: dict = {}
    if content_changed:
        fields.update(
            width=None,
            height=None,
            duration_seconds=None,
            created_at=None,
            latitude=None,
            longitude=None,
            **geocode.location_fields(None),
            thumbnail=None,
            vlm_description=None,
            description=None,
            checksum=None,
            phash=None,
            phash_done=False,
            geocode_done=False,
        )
    if needs_checksum:
        fields["checksum"] = _compute_checksum(fs, path, relative_path)

    video_info = poster = None
    if needs_thumbnail or needs_date:
        video_info, poster = _read_video(fs, path, relative_path, size)

    if video_info is not None:
        if video_info.duration is not None:
            fields["duration_seconds"] = video_info.duration
        if video_info.width and video_info.height:
            fields["width"], fields["height"] = video_info.width, video_info.height
        if video_info.created_at is not None and needs_date:
            fields["created_at"] = video_info.created_at.isoformat()
        if video_info.latitude is not None and video_info.longitude is not None and needs_thumbnail:
            fields["latitude"], fields["longitude"] = video_info.latitude, video_info.longitude
    if poster is not None and needs_thumbnail:
        if not fields.get("width"):
            fields["width"], fields["height"] = poster.size
        thumbnail = poster.copy()
        thumbnail.thumbnail(THUMBNAIL_SIZE)
        buffer = io.BytesIO()
        thumbnail.save(buffer, "JPEG")
        fields["thumbnail"] = buffer.getvalue()
        fields["phash"] = perceptual.dhash_from_bytes(fields["thumbnail"])
        fields["phash_done"] = True

    if needs_date and fields.get("created_at") is None:
        modified_at = storage.file_modified_at(info)
        if modified_at is not None:
            fields["created_at"] = modified_at.isoformat()

    if needs_thumbnail and fields.get("latitude") is not None and fields.get("longitude") is not None:
        fields.update(
            geocode.location_fields(_describe_location(fields["latitude"], fields["longitude"], relative_path))
        )

    fields["media_kind"] = "video"
    fields["content_type"] = _VIDEO_CONTENT_TYPES.get(
        os.path.splitext(relative_path)[1].lower(),
        mimetypes.guess_type(relative_path)[0] or "application/octet-stream",
    )
    fields["size_bytes"] = size
    # Never face/pet scanned. TRUE up front so no backfill ever visits it.
    fields["face_detection_done"] = True
    fields["pet_detection_done"] = True

    photo_id = _write_row(existing_row, relative_path, fields)

    # A video has no caption, so its description is composed from the
    # filename and place alone (best-effort; a no-op when not configured).
    if content_changed or not existing_row:
        enrich.enrich_description(photo_id)

    return "updated" if existing_row else "inserted"


def _run_florence_pipeline(photo_id: str, image, relative_path: str) -> None:
    """The "quasi-transactional" Florence-2 step for one photo: caption,
    then detect faces, then store the faces, then -- only once faces are
    safely stored -- store the caption as `vlm_description` and flip
    `face_detection_done` to TRUE together. That order, with both written
    last, is deliberate: `face_detection_done` is the dedicated signal
    "face detection has already run (and succeeded) for this photo" (see
    _sync_one_file). If this gets interrupted or fails at any point,
    neither is written, so the next sync retries captioning *and* face
    detection from scratch -- there's no state where a stale caption or
    half-updated face set is mistaken for "done".

    Faces for this photo are always cleared before (re)detecting, win or
    lose: either this is a genuine content change superseding old faces
    that no longer apply, or it's a retry of a previous attempt that didn't
    reach this point last time, which might have left faces stored without
    ever setting `face_detection_done` -- either way, old boxes must not
    survive alongside (or instead of) this attempt's result.

    `image` must already be RGB and EXIF-transposed, same precondition as
    chat.caption_image and face_detection.detect_faces.

    Once `vlm_description`/`face_detection_done` (and faces) are safely
    committed, also calls enrich.enrich_description(photo_id) --
    `photos.description`, the text
    actually shown in the UI, is a separate LLM-composed rewrite built
    from vlm_description plus whatever individuals/location/filename facts
    are available (see enrich.py's module docstring). Runs synchronously,
    inline, on this same executor-thread call -- enrich_description is
    itself best-effort and never raises, so this can't turn an enrichment
    failure into a sync failure."""
    storage.replace_faces(photo_id, [])

    vlm_description = _generate_vlm_description(image, relative_path)
    if vlm_description is None:
        return  # captioning failed/unconfigured -- retry everything next sync

    boxes = _detect_faces(image, relative_path)
    if boxes is None:
        return  # face detection failed/unconfigured -- retry everything next sync

    # Pets are optional and independent of the human pipeline: None here
    # means "didn't run" (disabled, or torch/torchvision missing), which
    # leaves pet_detection_done FALSE so the pets backfill picks the photo
    # up later, but must never stop the human faces/caption below from
    # being stored.
    pets = _detect_pets(image, relative_path)

    storage.replace_faces(photo_id, boxes + (pets or []))

    with get_connection() as conn:
        conn.execute(
            "UPDATE photos SET vlm_description = %s, face_detection_done = TRUE, pet_detection_done = %s "
            "WHERE id = %s",
            (vlm_description, pets is not None, photo_id),
        )
        conn.commit()

    enrich.enrich_description(photo_id)


def _generate_vlm_description(image, relative_path: str) -> Optional[str]:
    """Best-effort Florence-2 caption step of _run_florence_pipeline.
    `image` must already be RGB and EXIF-transposed. Mirrors the
    EXIF/thumbnail handling in _sync_one_file: missing torch/transformers
    (an optional, multi-GB dependency -- see chat.py's module docstring)
    or any other model failure is caught here rather than failing the
    sync, same reason a corrupt image doesn't fail the whole sync."""
    try:
        return chat.caption_image(image)
    except chat.ChatNotConfigured:
        # Common and expected when torch/transformers aren't installed --
        # debug, not info/warning, so it doesn't spam the log once per
        # photo across an entire library.
        logger.debug("Florence-2 not configured; skipping vlm_description for %r", relative_path)
        return None
    except Exception:
        logger.warning("Could not generate vlm_description for %r", relative_path, exc_info=True)
        return None


def _detect_faces(image, relative_path: str) -> Optional[list[dict]]:
    """Best-effort face-detection step of _run_florence_pipeline (named for
    the pipeline it's part of; the detection itself is face_detection.py's
    MTCNN, not Florence-2 -- see that module's docstring for why). `image`
    must already be RGB and EXIF-transposed. Returns the detected boxes
    (possibly an empty list -- "no faces found" is a valid, successful
    result, not a failure), or None if detection itself couldn't run/
    complete. Error handling mirrors _generate_vlm_description."""
    try:
        return face_detection.detect_faces(image)
    except face_detection.FaceDetectionNotConfigured:
        logger.debug("Face detection not configured; skipping for %r", relative_path)
        return None
    except Exception:
        logger.warning("Could not detect faces for %r", relative_path, exc_info=True)
        return None


def _detect_pets(image, relative_path: str) -> Optional[list[dict]]:
    """Best-effort pet-detection step of _run_florence_pipeline. Same
    precondition as _detect_faces. Returns the cat/dog boxes (possibly
    empty -- a valid result), or None if pet detection is switched off
    (LUMINARY_PET_DETECTION=0), isn't installed, or failed -- never raises,
    so it can't cost a photo its human faces."""
    if not get_pet_detection_enabled():
        return None
    try:
        return pet_detection.detect_pets(image)
    except pet_detection.PetDetectionNotConfigured:
        logger.debug("Pet detection not configured; skipping for %r", relative_path)
        return None
    except Exception:
        logger.warning("Could not detect pets for %r", relative_path, exc_info=True)
        return None


def _describe_location(latitude: float, longitude: float, relative_path: str) -> Optional[str]:
    """Best-effort reverse-geocode of a photo's GPS coordinates into a
    short, human-readable place description (geocode.reverse_geocode) --
    same error-handling shape as _generate_vlm_description/_detect_faces
    above: any failure (network, timeout, malformed response) is logged
    and swallowed, never fails the sync."""
    try:
        return geocode.reverse_geocode(latitude, longitude)
    except Exception:
        logger.warning("Could not reverse-geocode %r's GPS coordinates", relative_path, exc_info=True)
        return None


def _compute_checksum(fs, path: str, relative_path: str) -> Optional[str]:
    """Best-effort SHA-256 of the file's raw bytes (storage.compute_checksum)
    -- same error-handling shape as _generate_vlm_description/_detect_faces/
    _describe_location above: any failure (e.g. the backend becomes
    unreachable mid-sync) is logged and swallowed, leaving `checksum` NULL
    so this file is retried on the next sync rather than failing the whole
    run."""
    try:
        return storage.retry_transient(storage.compute_checksum, fs, path)
    except Exception:
        logger.warning("Could not compute checksum for %r", relative_path, exc_info=True)
        return None


def _delete_missing(existing: dict, seen: set) -> int:
    missing_ids = [row["id"] for filename, row in existing.items() if filename not in seen]
    if not missing_ids:
        return 0
    with get_connection() as conn:
        # No FK cascade (see database.py) -- clean up faces/tags explicitly.
        with conn.cursor() as cursor:
            removed = cursor.execute(
                "DELETE FROM faces WHERE photo_id = ANY(%s) RETURNING person_id", (missing_ids,)
            ).fetchall()
            repair_representative_thumbnails(conn, [row["person_id"] for row in removed])
            cursor.executemany(
                "DELETE FROM face_rejections WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM photo_tags WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM photo_notes WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM album_photos WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM trip_photos WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM trip_exclusions WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany(
                "DELETE FROM photo_embeddings WHERE photo_id = %s", [(photo_id,) for photo_id in missing_ids]
            )
            cursor.executemany("DELETE FROM photos WHERE id = %s", [(photo_id,) for photo_id in missing_ids])
        conn.commit()
    return len(missing_ids)


def _log_pending(paths: list, root: str, listing: dict, existing: dict) -> None:
    """Says up front how much model work this run has, from the listing and
    the index alone (no file is opened)."""
    new = changed = retry = 0
    for path in paths:
        row = existing.get(path[len(root) + 1 :])
        if row is None:
            new += 1
        elif listing[path].get("size") != row["size_bytes"]:
            changed += 1
        elif not row["face_detection_done"]:
            retry += 1
    logger.info(
        "Sync: %d new, %d changed and %d unfinished file(s) need captioning, face detection and an LLM description",
        new,
        changed,
        retry,
    )


async def _run_sync() -> None:
    loop = asyncio.get_running_loop()
    try:
        fs, root = await loop.run_in_executor(_executor, _fs_and_root)
        listing = await loop.run_in_executor(_executor, functools.partial(fs.find, root, detail=True))
        paths = select_media_paths(list(listing))
        existing = await loop.run_in_executor(_executor, _load_existing)

        logger.info("Sync found %d photo(s) under %s", len(paths), root)
        progress.set_total(len(paths))
        if not paths and existing:
            # An unmounted share or a wrong LUMINARY_PHOTOS_URI lists as empty.
            # Believing it would delete every row, with its tags and notes.
            message = (
                f"No photos found under {redact_uri(root)}, but the index holds {len(existing)}; "
                "nothing was deleted. Check that the library is mounted and LUMINARY_PHOTOS_URI is right. "
                "If it really was emptied, purge the index from the Manage page."
            )
            logger.error(message)
            progress.fail(message)
            return
        _log_pending(paths, root, listing, existing)

        seen: set = set()
        semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

        async def handle(path: str) -> None:
            relative_path = path[len(root) + 1 :]
            seen.add(relative_path)
            async with semaphore:
                if jobs.cancelled():
                    return
                try:
                    outcome = await loop.run_in_executor(
                        _executor, _sync_one_file, fs, path, relative_path, existing.get(relative_path)
                    )
                except Exception:
                    # One file's backend/database failure skips that file,
                    # not the whole run. It's already in `seen` above, so
                    # an existing row is left exactly as it was (never
                    # deleted as "missing") and the next sync retries it.
                    logger.warning("Could not sync %r; skipping it this run", relative_path, exc_info=True)
                    outcome = "failed"
            progress.record(outcome)

        await asyncio.gather(*(handle(path) for path in paths))

        if jobs.cancelled():
            # Not every file was seen, so "missing" rows can't be told
            # from "not reached yet" -- never run the delete step.
            logger.info("Sync cancelled after %d of %d file(s)", progress.snapshot()["processed"], len(paths))
            progress.cancel()
            return

        deleted = await loop.run_in_executor(_executor, _delete_missing, existing, seen)
        # Trips are derived from dates + GPS, which this sync may just have
        # changed. Run inline, while sync still holds the job slot, so the
        # face matching chained below never finds the slot taken. Never
        # fails the sync (see trips.rebuild_quietly).
        await loop.run_in_executor(_executor, trips.rebuild_quietly)
        progress.finish(deleted=deleted)
        summary = progress.snapshot()
        logger.info(
            "Sync completed: %d inserted, %d updated, %d deleted, %d failed (of %d found)",
            summary["inserted"],
            summary["updated"],
            summary["deleted"],
            summary["failed"],
            summary["total"],
        )
    except Exception as exc:
        logger.exception("Sync failed")
        progress.fail(str(exc))
