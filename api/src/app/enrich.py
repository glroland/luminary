"""Composes `photos.description` -- the description actually shown in the
UI -- by having a general-purpose LLM (any OpenAI-*compatible* chat
endpoint, the same `LUMINARY_OPENAI_*` configuration chat.py's "openai"
backend already uses) rewrite whichever facts are already on hand for a
photo into a short, natural-language description: its Florence-2 caption
(`vlm_description`, chat.caption_image, run once at index time), the
individuals currently tagged in it, its reverse-geocoded location
(`location_name`, geocode.py), and its filename/path.

This is deliberately a second, separate pass over facts already computed
elsewhere, written by a (usually larger/more capable) general chat model,
not another vision-model description of the image itself --
enrich_description() never looks at the image again, only at text already
in the database. That keeps it cheap (no image download/decode/upload) and
is what makes it reasonable to call synchronously, inline, from several
different request/job code paths below, the same way chat.py's own
POST /api/photos/{id}/chat already makes a synchronous openai call as part
of handling a request.

enrich_description(photo_id) is called everywhere the facts it composes
from can change for a photo:

1. sync.py's _run_florence_pipeline, right after a fresh vlm_description
   and face set are written -- the first description for a newly indexed
   or changed photo, generated even before anyone is tagged in it
   (individuals is simply empty at that point).
2. (people.py does not call it: manual tagging is left to the worker's daily
   `descriptions` step, to keep LLM and embedding work out of the API.)
3. recognition.py's auto-tagging, once per photo (not once per face) after
   a "Refresh Faces" run auto-matches at least one of its faces, since who
   is in the photo changed.
4. The worker's `descriptions` step (start_refresh below), for photos whose
   description is missing or out of date.

All of them skip the model when the facts hash stored with the description
(`description_facts_hash`) still matches.

Best-effort throughout, same shape as every other derived field computed
in this app (geocode.py's reverse_geocode, chat.py's caption_image/
detect_faces): a failure (missing config, network error, malformed
response) is logged and leaves `description` as whatever it already was
(not cleared to NULL -- a stale-but-present description beats losing it to
a transient failure), never raised to the caller. None of the call sites
above treat this as something whose failure should fail the
sync/refresh it's attached to.

On every successful generation, `_compose` logs the full prompt sent to
the model and its raw response at INFO, tagged with the photo id -- the
only way to see exactly what the model was asked and what it actually said
back, which matters because "the description is too short/vague/wrong"
is otherwise unverifiable without it.

Every successful generation also regenerates the description's `photo_embeddings` rows
(embeddings.py, embeddings.embed_description) -- one vector embedding per
sentence of the description text, for similarity search (storage.
find_similar_photos). That's a separate module since it has its own model/
dimension concerns independent of this one's chat-completion model; see
its docstring for why.

start_refresh() is the worker's catch-up: missing or out-of-date descriptions
only, or every photo with `rescan` (e.g. after editing _build_prompt or changing
the model, neither of which is part of the facts hash).
"""

import asyncio
import hashlib
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from . import embeddings, jobs, tracing
from .database import get_connection

logger = logging.getLogger(__name__)

MAX_CONCURRENCY = 8
_executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENCY)

# A few sentences, not a one-liner, but still short enough to keep the
# UI's description paragraph (PhotoModal.jsx's .photo-modal-description)
# from growing unwieldy.
_MAX_TOKENS = 600


class EnrichmentNotConfigured(Exception):
    """Raised when the openai chat backend isn't configured -- mirrors
    chat.ChatNotConfigured, but kept as this module's own exception (rather
    than reusing that one) since the two are only coincidentally backed by
    the same config right now; chat.py and enrich.py otherwise don't
    depend on each other."""


def _photo_facts(photo_id: str) -> Optional[dict]:
    """Gathers the raw facts enrich_description composes a description
    from: the photo's filename/vlm_description/location_name, plus the
    distinct names of every individual currently tagged in it (a plain
    join on faces.person_id, not people.list_faces_for_individual -- this
    needs "every person in this photo", the inverse direction). None if
    the photo doesn't exist (e.g. deleted since whatever triggered this
    call was still in flight)."""
    with get_connection() as conn:
        photo = conn.execute(
            "SELECT filename, vlm_description, location_name, media_kind FROM photos WHERE id = %s", (photo_id,)
        ).fetchone()
        if not photo:
            return None
        individuals = conn.execute(
            "SELECT DISTINCT i.name, i.kind FROM faces f JOIN individuals i ON i.id = f.person_id "
            "WHERE f.photo_id = %s ORDER BY i.name",
            (photo_id,),
        ).fetchall()
    return {
        "filename": photo["filename"],
        "vlm_description": photo["vlm_description"],
        "location_name": photo["location_name"],
        "media_kind": photo["media_kind"],
        "individuals": [row["name"] for row in individuals if row["kind"] != "pet"],
        "pets": [row["name"] for row in individuals if row["kind"] == "pet"],
    }


def facts_hash(facts: dict) -> str:
    """Fingerprint of everything a description is composed from. Stored with
    the description; while it matches, the LLM isn't asked again. The prompt
    wording and model are left out on purpose: changing those rewrites
    nothing until `descriptions --rescan`."""
    parts = [
        facts["filename"],
        facts["vlm_description"],
        facts["location_name"],
        facts["media_kind"],
        sorted(facts["individuals"]),
        sorted(facts["pets"]),
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _library_facts() -> dict[str, dict]:
    """_photo_facts for every photo, in two queries, plus each row's current
    `description`/`description_facts_hash` and whether it has been embedded."""
    with get_connection() as conn:
        photos = conn.execute(
            "SELECT p.id, p.filename, p.vlm_description, p.location_name, p.media_kind, p.description, "
            "p.description_facts_hash, EXISTS (SELECT 1 FROM photo_embeddings e WHERE e.photo_id = p.id "
            "AND e.source_type = %s) AS embedded FROM photos p",
            (embeddings.SOURCE_DESCRIPTION,),
        ).fetchall()
        tagged = conn.execute(
            "SELECT DISTINCT f.photo_id, i.name, i.kind FROM faces f JOIN individuals i ON i.id = f.person_id"
        ).fetchall()
    library = {row["id"]: {**row, "individuals": [], "pets": []} for row in photos}
    for row in tagged:
        if row["photo_id"] in library:
            library[row["photo_id"]]["pets" if row["kind"] == "pet" else "individuals"].append(row["name"])
    return library


def seed_fingerprints() -> int:
    """Records today's facts as the fingerprint of any description that has
    none (written before fingerprints existed), so upgrading doesn't rewrite
    the whole library. Idempotent: every description written since carries one."""
    updates = [
        (facts_hash(facts), photo_id)
        for photo_id, facts in _library_facts().items()
        if facts["description"] and not facts["description_facts_hash"]
    ]
    if updates:
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.executemany("UPDATE photos SET description_facts_hash = %s WHERE id = %s", updates)
            conn.commit()
        logger.info("Recorded what %d existing description(s) were built from", len(updates))
    return len(updates)


def _pending_work(rescan: bool) -> tuple[list[str], list[str]]:
    """(photos needing an LLM rewrite, photos needing only their embedding)."""
    if not rescan:
        seed_fingerprints()
    rewrite, embed = [], []
    for photo_id, facts in _library_facts().items():
        if rescan or not facts["description"] or facts["description_facts_hash"] != facts_hash(facts):
            rewrite.append(photo_id)
        elif not facts["embedded"]:
            embed.append(photo_id)
    return rewrite, embed


def _build_prompt(facts: dict) -> str:
    # A movie has no caption to build on -- only its name and place.
    noun = "video" if facts.get("media_kind") == "video" else "photo"
    lines = [f"{noun.capitalize()} filename/path: {facts['filename']}"]
    if facts["vlm_description"]:
        lines.append(f"Automated image caption: {facts['vlm_description']}")
    if facts["location_name"]:
        lines.append(f"Location: {facts['location_name']}")
    if facts["individuals"]:
        lines.append(f"People identified in the photo: {', '.join(facts['individuals'])}")
    if facts.get("pets"):
        lines.append(f"Pets identified in the photo (animals, not people): {', '.join(facts['pets'])}")
    lines.append(
        f"\nWrite a detailed, natural-language description (3-5 sentences) of this {noun} for a "
        "personal photo library, weaving in whichever of the facts above are useful. Describe the "
        "scene vividly -- setting, mood, notable details -- rather than a one-line summary. Don't "
        "invent details beyond what's given above, don't mention the filename literally, and don't "
        "mention that this description or the caption was computer-generated -- just describe the "
        "photo naturally, as a caption."
    )
    return "\n".join(lines)


def _compose(photo_id: str, facts: dict) -> str:
    from openai import OpenAI  # lazy: keep this an optional dependency at import time, like chat.py

    from .config import get_openai_api_key, get_openai_model

    api_key = get_openai_api_key()
    model = get_openai_model()
    if not api_key or not model:
        raise EnrichmentNotConfigured(
            "Description enrichment isn't configured: set LUMINARY_OPENAI_API_KEY and "
            "LUMINARY_OPENAI_MODEL (and LUMINARY_OPENAI_BASE_URL if this isn't api.openai.com)."
        )

    prompt = _build_prompt(facts)
    from .chat import build_openai_client

    client = build_openai_client(OpenAI, api_key)
    messages = [{"role": "user", "content": prompt}]
    # One trace per rewrite (tracing.py), a single model call.
    span = tracing.start_trace(
        "enrich_description", "CHAT_MODEL", inputs={"messages": messages}, tags={"photo.id": photo_id}
    )
    try:
        response = client.chat.completions.create(model=model, messages=messages, max_tokens=_MAX_TOKENS)
        description = response.choices[0].message.content.strip()
    except Exception as exc:
        from .chat import _log_upstream_error_body  # same diagnostic chat.py's openai calls use

        _log_upstream_error_body(exc)
        span.end(error=exc)
        raise
    span.set_attributes(tracing.llm_attributes(model, getattr(response, "usage", None)))
    span.end(outputs={"role": "assistant", "content": description})
    logger.info(
        "Description enrichment for photo %s -- prompt: %s -- response: %s", photo_id, prompt, description
    )
    return description


def enrich_description(photo_id: str, force: bool = False) -> bool:
    """Best-effort: regenerate and store photos.description for one photo,
    unless it already has one built from the same facts (`force` skips that).
    Never raises -- every call site treats this as a side effect, not
    something whose failure should fail the sync/refresh it's
    attached to (see this module's docstring for the full list). Returns
    whether a description was actually (re)generated -- start_refresh()
    below uses this to report how many of the library it actually updated,
    the four individual call sites above just ignore it."""
    facts = _photo_facts(photo_id)
    if facts is None:
        return False
    fingerprint = facts_hash(facts)
    if not force:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT description, description_facts_hash FROM photos WHERE id = %s", (photo_id,)
            ).fetchone()
        if row and row["description"] and row["description_facts_hash"] == fingerprint:
            return False

    try:
        description = _compose(photo_id, facts)
    except EnrichmentNotConfigured as exc:
        logger.debug("Skipping description enrichment for photo %s: %s", photo_id, exc)
        return False
    except Exception:
        logger.warning("Could not enrich description for photo %s", photo_id, exc_info=True)
        return False

    with get_connection() as conn:
        conn.execute(
            "UPDATE photos SET description = %s, description_facts_hash = %s WHERE id = %s",
            (description, fingerprint, photo_id),
        )
        conn.commit()

    # The embedding must always describe the *current* description text --
    # regenerate it in lockstep, right here, rather than on any separate
    # schedule. Best-effort in its own right (see embeddings.py's module
    # docstring); its own success/failure is independent of the
    # description update above, which has already committed either way.
    if not embeddings.embed_description(photo_id):
        # Drop the old text's vectors, so the next worker run sees this
        # photo still needs embedding.
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM photo_embeddings WHERE photo_id = %s AND source_type = %s",
                (photo_id, embeddings.SOURCE_DESCRIPTION),
            )
            conn.commit()
    return True


class _RefreshProgress:
    """Same shape/locking as sync.py's _SyncProgress/recognition.py's
    _RefreshProgress -- see their docstrings for the reasoning (atomic
    try_start() so a caller polling status right after POST
    /api/descriptions/refresh can't observe a stale terminal status from a
    previous run)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {"status": "idle", "processed": 0, "total": 0, "updated": 0, "error": None}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def try_start(self) -> bool:
        with self._lock:
            if self._state["status"] == "running":
                return False
            self._state = {"status": "running", "processed": 0, "total": 0, "updated": 0, "error": None}
            return True

    def set_total(self, total: int) -> None:
        with self._lock:
            self._state["total"] = total

    def reset(self) -> None:
        """For tests -- see conftest.py's `client` fixture, which resets
        this module-level singleton between tests the same way it already
        does for sync.progress/recognition.progress."""
        with self._lock:
            self._state = {"status": "idle", "processed": 0, "total": 0, "updated": 0, "error": None}

    def record(self, updated: bool) -> None:
        with self._lock:
            self._state["processed"] += 1
            if updated:
                self._state["updated"] += 1

    def finish(self) -> None:
        with self._lock:
            self._state["status"] = "completed"
            jobs.release(jobs.DESCRIPTIONS)

    def fail(self, error: str) -> None:
        with self._lock:
            self._state["status"] = "error"
            self._state["error"] = error
            jobs.release(jobs.DESCRIPTIONS)

    def cancel(self) -> None:
        with self._lock:
            self._state["status"] = "cancelled"
            jobs.release(jobs.DESCRIPTIONS)


progress = _RefreshProgress()
_thread: Optional[threading.Thread] = None


def start_refresh(rescan: bool = False) -> dict:
    """Kick off a background description refresh in its own thread/event loop
    if one isn't already running -- same rationale and shape as
    sync.start_sync() (try_start() flips to "running" synchronously before
    this returns). Only photos with no description, or whose facts changed
    since it was written, unless `rescan`."""
    global _thread
    jobs.try_claim(jobs.DESCRIPTIONS)  # raises jobs.JobBusy if any job is running
    progress.try_start()
    logger.info("Starting description refresh (rescan=%s)", rescan)
    _thread = jobs.run_in_thread(jobs.DESCRIPTIONS, lambda: _run_refresh(rescan))
    return progress.snapshot()


async def _run_refresh(rescan: bool = False) -> None:
    loop = asyncio.get_running_loop()
    try:
        rewrite, embed = await loop.run_in_executor(_executor, _pending_work, rescan)
        logger.info(
            "Descriptions: %d photo(s) need an LLM rewrite, %d need only their search embedding",
            len(rewrite),
            len(embed),
        )
        progress.set_total(len(rewrite) + len(embed))

        semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

        async def handle(photo_id: str, work) -> None:
            async with semaphore:
                if jobs.cancelled():
                    return
                updated = await loop.run_in_executor(_executor, work, photo_id)
            progress.record(updated)

        def rewrite_one(photo_id: str) -> bool:
            return enrich_description(photo_id, force=True)

        await asyncio.gather(
            *(handle(photo_id, rewrite_one) for photo_id in rewrite),
            *(handle(photo_id, embeddings.embed_description) for photo_id in embed),
        )

        if jobs.cancelled():
            logger.info("Description refresh cancelled after %d photo(s)", progress.snapshot()["processed"])
            progress.cancel()
            return

        progress.finish()
        logger.info(
            "Description refresh completed: %d updated of %d photo(s)",
            progress.snapshot()["updated"],
            len(rewrite) + len(embed),
        )
    except Exception as exc:
        logger.exception("Description refresh failed")
        progress.fail(str(exc))
