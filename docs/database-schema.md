# Database schema

Luminary's API stores photo metadata, generated thumbnails, and detected
faces in Postgres — a remote server managed independently of this repo's
Helm chart/ArgoCD app (see the README's "Database" section and `db/`).
Original photo files themselves are never stored here; they stay on the
configured photos backend (`LUMINARY_PHOTOS_URI`) and are only read, never
written (see CLAUDE.md's hard invariant).

There are six tables, `photos`, `faces`, `individuals`, `tags`,
`photo_tags`, and `face_rejections`, all created by
[`db/create_tables.sql`](../db/create_tables.sql) and mirrored by
`database.py`'s `init_db()` (run on every API startup). **There is no
migrations framework** — a schema change means updating both of those
together, by hand (see `faces.person_id` and `photos.location_name` below
for examples of that: a column added after its table already existed, via
`ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in both places), plus staging
the same statements
in [`db/update.sql`](../db/update.sql) so an already-provisioned database
can be patched in place via `make db-update` instead of a full
`make db-recreate` drop/rebuild — see the README's "Database" section.

## `photos`

One row per indexed photo. Rows are inserted/updated/deleted exclusively by
`sync.py`'s reconciliation (the worker's `sync` step) and `storage.delete_photo`
(`DELETE /api/photos/{id}`) — there's no other write path.

| Column         | Type               | Nullable | Description |
|-----------------|--------------------|----------|--------------|
| `id`            | `TEXT`             | no       | Primary key. A `uuid4` string, generated when a file is first indexed (`sync._sync_one_file`); stable across re-syncs as long as the file's path doesn't change. |
| `filename`      | `TEXT`             | no       | Path of the file *relative to the photos root*, exactly as discovered (e.g. `vacation/2019/beach.jpg`). This is the correlation key sync uses to match a discovered file back to its row — not `id`. |
| `content_type`  | `TEXT`             | no       | Guessed from the filename via `mimetypes.guess_type` (e.g. `image/jpeg`), not sniffed from file contents. |
| `size_bytes`    | `BIGINT`           | no       | File size as reported by the photos backend (`fs.info`). Sync's primary "has this file changed?" signal — a size mismatch against this column triggers a full reprocess. |
| `width`         | `INTEGER`          | yes      | Pixel width *after* EXIF orientation is applied (`ImageOps.exif_transpose`), so a portrait photo shot on a sideways-held sensor is recorded as portrait. `NULL` if the file couldn't be opened/decoded (see `vlm_description`). |
| `height`        | `INTEGER`          | yes      | Same as `width`, post-transpose. |
| `created_at`    | `TEXT`             | yes      | ISO 8601 timestamp string, **not** a native `TIMESTAMP` column. The photo's EXIF `DateTimeOriginal`/`DateTimeDigitized`/`DateTime` (treated as UTC — EXIF carries no timezone), else the date in its XMP packet, else the file's modification time on the photos backend (local, SMB, S3). `NULL` when none of those exists — never the time it was indexed. Stored as text so the API can pass it straight through to JSON without a conversion step. |
| `latitude`      | `DOUBLE PRECISION` | yes      | Decimal degrees, decoded from the EXIF GPS IFD (`_extract_exif`). `NULL` if the photo has no GPS tags. |
| `longitude`     | `DOUBLE PRECISION` | yes      | Same as `latitude`. |
| `location_name` | `TEXT`             | yes      | Short, human-readable reverse-geocoded description of `latitude`/`longitude` (e.g. `"Boone, North Carolina"` or `"Grandfather Mountain State Park, Blowing Rock, North Carolina"`), via `geocode.reverse_geocode` (see the README's "Reverse geocoding" section). `NULL` exactly when `latitude`/`longitude` are (no GPS data), or if the lookup failed — best-effort, same as `thumbnail`/`vlm_description` below. Only (re)computed when `latitude`/`longitude` are themselves re-extracted from EXIF, i.e. on a genuine content change — no separate backfill pass for photos indexed before this column existed. |
| `thumbnail`     | `BYTEA`            | yes      | A 320×320 (max) JPEG, generated at index time by `storage.THUMBNAIL_SIZE`/`sync._sync_one_file`. `NULL` until generated, or permanently if the source file couldn't be decoded — thumbnailing is best-effort and never fails the whole sync. Deliberately excluded from `storage.METADATA_COLUMNS`/`list_photos`/`get_photo` so listing photos never pulls thumbnail bytes off disk; only `get_thumbnail` (`GET /api/photos/{id}/thumbnail`) reads this column. |
| `vlm_description` | `TEXT`           | yes      | Florence-2-generated caption (`chat.caption_image`, run from `sync._run_florence_pipeline`). `NULL` if Florence-2 isn't configured, hasn't run yet, or failed. Doubles as the signal for "face detection has already run for this photo too" (see `faces` below) — there's no separate column for that. Not shown directly in the UI — it's one of the inputs `description` below is composed from, not the user-facing text itself. Used to be the column named `description`; see "Write ordering" below for the rename. |
| `location_country` / `location_state` / `location_city` | `TEXT` | yes | The same Nominatim lookup's structured parts (`address.country` — normalised to `"United States"` for any US result —, `state`, and city/town/village/…/county), written together with `location_name` by `geocode.location_fields()`. The web sidebar's "By Location" tree is built from these (country at the root, US skipped so states are the root, then state, then city). `NULL` with `location_name`, and for photos geocoded before these columns existed until `locations --rescan` is run (they show under "Location Unknown"). |
| `description`   | `TEXT`             | yes      | The description actually shown in the UI (`PhotoModal.jsx`) — an LLM-composed rewrite (`enrich.enrich_description`, any OpenAI-*compatible* chat endpoint, same `LUMINARY_OPENAI_*` config `chat.py`'s `"openai"` backend uses) weaving together `vlm_description`, the names of any individuals currently tagged in the photo (via `faces.person_id`/`individuals.name`), `location_name`, and `filename`. `NULL` until that's succeeded at least once for this photo; a later failure leaves whatever value was already there rather than clearing it. Regenerated every time any of those inputs can change — a sync that (re)writes `vlm_description`, an auto-match (`recognition.py`), or the worker's daily `descriptions` step. Manual tagging (`people.py`) never rewrites it; untagging, re-tagging to someone else and deleting an individual clear it to `NULL` until that step runs. |
| `description_facts_hash` | `TEXT` | yes | SHA-256 of the facts `description` was composed from (`enrich.facts_hash`). The LLM is called again only when it no longer matches. |
| `geocode_done` | `BOOLEAN` | no | `DEFAULT FALSE`. The worker's `locations` step has looked this photo up, so one with no address isn't retried. Reset when the file's content changes. |
| `checksum`      | `TEXT`             | yes      | SHA-256 hex digest of the file's raw bytes (`storage.compute_checksum`), for reliably telling whether two files are byte-identical — unlike `size_bytes`, a collision here is cryptographically implausible. (Re)computed whenever `content_changed` (same as `width`/`height`), and otherwise lazily backfilled by `sync._sync_one_file`'s `needs_checksum` for any row where it's still `NULL` (e.g. a database indexed before this column existed) — there's no SQL-only backfill for it, since computing it requires actually reading the file, same reasoning as the `faces.thumbnail` backfill gap below. Computed independently of the image-decode step, so a corrupt/undecodable image still gets a checksum even though its `width`/`height`/`thumbnail` come back `NULL`. |
| `media_kind`    | `TEXT`             | no (`'image'`) | `'image'`, `'video'` or `'animated'` (animated GIF/WebP/APNG — still an `<img>`, but badged in the gallery). Set by `sync.py` whenever it reads the file; existing rows read `'image'` (a constant `DEFAULT`, so no backfill), except `.gif` rows, which `database.backfill_data()` marks `'animated'`. A `'video'` row's `thumbnail` is its poster frame, it is never face/pet scanned (`face_detection_done`/`pet_detection_done` are written `TRUE`), and the face-refresh and pet-backfill jobs skip it. See `docs/video-support.md`. |
| `duration_seconds` | `DOUBLE PRECISION` | yes | A video's length (`ffprobe`); `NULL` for everything else, and for a video ffmpeg couldn't read. |
| `rotation` | `INTEGER` | no (`0`) | User-set display rotation: degrees **clockwise**, `0`–`359`, always a multiple of 45 (`PUT /api/photos/{id}/rotation` normalizes `-45` to `315`). Never applied to the file on the photos backend and never baked into `thumbnail` (which stays the upright image `sync.py` made, so `0` is lossless and duplicate detection is unaffected): the thumbnail and `/original` endpoints turn the image when serving (`storage.render_rotated`) — quarter turns as JPEG, other angles as WebP with a transparent background — and the thumbnail ETag includes it. `width`/`height` stay the upright size. Only `media_kind = 'image'` rows can be rotated; a re-sync leaves it alone. |
| `phash`         | `BIGINT`           | yes      | 64-bit perceptual hash (`perceptual.dhash`) of the stored thumbnail, as a signed integer, for finding resized/re-encoded/reformatted duplicates (see `docs/duplicate-detection.md`). Compare with `perceptual.hamming`. `NULL` for a photo with no thumbnail or a flat (single-colour) image. Set by `sync._sync_one_file` whenever the thumbnail is (re)generated, cleared with the other derived fields on `content_changed`, and backfilled from the stored thumbnail by `database.backfill_data()` — no backend read needed. |
| `phash_done`    | `BOOLEAN`          | no       | `DEFAULT FALSE`. Whether hashing has been attempted for the current thumbnail, so a flat image (`phash` still `NULL`) isn't retried on every startup. |
| `pet_detection_done` | `BOOLEAN`      | no       | `DEFAULT FALSE`. `TRUE` once `pet_detection.py` has successfully run for this photo (`sync._run_florence_pipeline`). Separate from `face_detection_done` on purpose: every photo indexed before pets existed has that one `TRUE`, and a pets backfill must be able to tell them apart from scanned ones. Stays `FALSE` when pet detection is switched off (`LUMINARY_PET_DETECTION=0`), isn't installed, or failed — which never costs the photo its human faces. Reset to `FALSE` when the file's content changes. |

No indexes beyond the primary key (see `photo_embeddings` below for the
HNSW index over embeddings) — every other
query is by `id` or an unfiltered `ORDER BY created_at DESC` scan
(`list_photos`), which doesn't need one.

## `faces`

Zero or more rows per photo, one per face Florence-2's general object
detection found (filtered to "face" labels — see `chat.py`'s module
docstring for why general detection, not phrase grounding, is what finds
*every* face in a photo rather than just one matching a text prompt).
Written exclusively by `storage.replace_faces`, called from
`sync._run_florence_pipeline`.

| Column     | Type               | Nullable | Description |
|-------------|--------------------|----------|--------------|
| `id`        | `TEXT`             | no       | Primary key. A `uuid4` string, generated fresh every time faces are (re)detected for a photo — not stable across re-syncs the way `photos.id` is. |
| `photo_id`  | `TEXT`             | no       | Logically references `photos.id` — see "No foreign key" below. |
| `x1`        | `DOUBLE PRECISION` | no       | Left edge of the detected face's bounding box, in the *original* photo's own pixel coordinate space (matching `photos.width`/`height`, i.e. post-EXIF-transpose) — not normalized to 0–1, and not relative to any resized/thumbnail version. |
| `y1`        | `DOUBLE PRECISION` | no       | Top edge, same coordinate space. |
| `x2`        | `DOUBLE PRECISION` | no       | Right edge. |
| `y2`        | `DOUBLE PRECISION` | no       | Bottom edge. |
| `person_id` | `TEXT`             | yes      | Assigned via `people.tag_face` (`POST /api/faces/{id}/tag`, manual) or `recognition.py`'s face matching (the worker's `faces` step, automatic) — logically references `individuals.id` (see "No foreign key" below). `NULL` until either tags this face; Florence-2's detection pass never sets this itself. See `tag_source` for which of the two set it. |
| `thumbnail` | `BYTEA`            | yes      | A small (160×160 max) JPEG crop of *this* face, set alongside `person_id` whether the tag is manual or automatic — the management page's per-individual face list (`GET /api/individuals/{id}/faces`, `GET /api/faces/{id}/thumbnail`) reads this, one row per tagged face, unlike `individuals.representative_thumbnail` below which only ever holds the latest. Always `NULL` exactly when `person_id` is — `people.tag_face`/`untag_face`/`delete_individual`/`recognition.py`'s auto-tagging all keep the two in lockstep, clearing/setting both together. |
| `tag_source` | `TEXT`            | yes      | `'manual'` (`people.tag_face`, or a user confirming an auto tag: `people.confirm_faces`) or `'auto'` (`recognition.py`'s "Refresh Faces", matched by face-embedding similarity against that person's *manually* tagged faces only — see `recognition.py`'s module docstring for why auto matches never themselves become future reference faces). `NULL` exactly when `person_id` is. Drives the "auto-detected"/"auto" badges in `PhotoModal.jsx`'s "People in this photo" panel and `ManagementPage.jsx`'s per-face thumbnails. |
| `match_confidence` | `DOUBLE PRECISION` | yes | Cosine similarity score from `recognition.py`'s match (0–1-ish, higher is more confident). `NULL` for manual tags and untagged faces. Stored for troubleshooting/future use; not currently surfaced in any API response or UI. |
| `kind` | `TEXT` | no | `'person'` (default; `face_detection.py`'s MTCNN) or `'pet'` (`pet_detection.py`). Added with a constant `DEFAULT`, so every pre-existing row correctly reads `'person'` with no backfill. A face can only be tagged to an `individuals` row of the same `kind` (`people.tag_face` raises `KindMismatch` → `409`), and `recognition.py` only ever considers `'person'` faces. |
| `species` | `TEXT` | yes | `'cat'` or `'dog'` for a pet; `NULL` for a person. A pet's box is the whole animal, not its face. |
| `detection_confidence` | `DOUBLE PRECISION` | yes | MTCNN's own per-candidate detection probability (`face_detection.detect_faces`) — the same score `LUMINARY_FACE_DETECTION_THRESHOLD` is compared against to decide whether a box is reported at all, set for every freshly (re)detected row regardless of tag state. Unrelated to `match_confidence` above (a different, later score answering *whose* face this is, not *whether* it's a face). `NULL` for any row detected before this column existed — there's no stored probability to backfill it from, only a future sync/"Refresh Faces" redetect. Surfaced in `GET /api/photos/{id}/faces` (`FaceBox.detection_confidence`) and shown as a rounded percentage on every face box in `PhotoModal.jsx`'s "f" overlay. |
| `embedding` | `BYTEA` | yes | float32 bytes of this box's embedding, written by `recognition.py` the first time it embeds an untagged face (cache: later refreshes compare vectors instead of re-reading the original). Cleared with the row on re-detection, since a re-detected face gets a new `id`. `NULL` until a refresh has seen the face. |
| `embedding_model` | `TEXT` | yes | Which embedder produced `embedding` (`recognition._embedder_id`); a mismatch (e.g. `LUMINARY_PET_EMBEDDING_MODEL` changed) makes the cache ignored and refreshed. |

**Backfill for faces tagged before `tag_source` existed**: a face tagged
via `people.tag_face` *before* this column was added has `person_id` set
but `tag_source` left `NULL` by the bare `ALTER TABLE ... ADD COLUMN`
(adding a column never backfills existing rows). Since
`recognition._reference_embeddings()` only considers `tag_source =
'manual'` rows, that left every pre-existing manual tag invisible to
"Refresh Faces" — it would report `"no individuals have a manually tagged
face yet"` even on a database with plenty of them. Fixed by a one-time
`UPDATE faces SET tag_source = 'manual' WHERE person_id IS NOT NULL AND
tag_source IS NULL` backfill, now in both `database.py`'s `init_db()`
(so it self-heals on every API startup) and `db/create_tables.sql`; a
no-op once applied, so it's left in permanently rather than removed after
one use.

**Backfill for faces tagged before `thumbnail` existed**: same gap, one
column earlier — a face tagged before `faces.thumbnail` existed has
`person_id` set but `thumbnail` still `NULL` forever. Unlike `tag_source`
above, this one can't be fixed with a bare SQL `UPDATE` (there's no value
to copy from another column — it has to be re-cropped from the photo's
original bytes, real I/O), so it doesn't live in `init_db()`. Instead,
`recognition._backfill_missing_reference_thumbnails()` runs it lazily,
once per "Refresh Faces" run, right before `_reference_embeddings()` reads
`faces.thumbnail` — a no-op (one cheap query, zero rows) once everything's
backfilled. Without this, such a face is invisible to `_reference_embeddings()`'s
`thumbnail IS NOT NULL` filter, so that individual has *no* reference
embedding at all and can never be auto-matched against no matter what
`LUMINARY_FACE_MATCH_THRESHOLD` is set to — a stricter failure than the
`tag_source` gap above (that one at least left the row visible once
`tag_source` was backfilled; this one hides it regardless).

### Indexes

- `idx_faces_photo_id` on `(photo_id)` — every read of this table
  (`storage.get_faces`, `GET /api/photos/{id}/faces`) filters by
  `photo_id`, and every sync deletes by it too (`sync._delete_missing`).
- `idx_faces_person_id` on `(person_id)` — `people.list_faces_for_individual`
  (`GET /api/individuals/{id}/faces`, the management page's per-individual
  face list) filters by it.

### No foreign key

Neither `faces.photo_id` nor `faces.person_id` has a `REFERENCES ...`
constraint or cascade. For `photo_id` this is deliberate: Postgres can
enforce the relationship, but this app already deletes dependent face rows
explicitly and in the right order wherever a photo row is removed or
replaced — `storage.delete_photo` and `sync._delete_missing` delete from
`faces` before `photos`, and `storage.replace_faces` always deletes a
photo's old faces before inserting new ones, even when the new set is
empty. For `person_id`, `people.tag_face` checks both the face and the
individual exist before writing the tag, so the same "app-enforced, not
database-enforced" rationale applies — adding either constraint wouldn't
change application behavior; keep both in mind as *documentation* of the
relationship rather than database-enforced.

### Write ordering: faces before `vlm_description`

`sync._run_florence_pipeline` always clears and (re)writes a photo's faces
*before* writing its `vlm_description`, never after. That ordering is what
lets `photos.vlm_description IS NOT NULL` double as "face detection has
already run (and succeeded) for this photo", without a separate boolean
column. If the pipeline is interrupted or fails partway, `vlm_description`
stays `NULL` and the next sync retries captioning *and* face detection from
scratch — there's no state where a half-written face set is mistaken for
"done". Don't reorder those two writes. Once `vlm_description` is written,
the pipeline also calls `enrich.enrich_description` to (re)compose
`description` from it (see that column's row above) — that call is
best-effort and never raises, so it can't turn an enrichment failure into a
sync failure, and it doesn't affect the `vlm_description IS NOT NULL`
signal either way.

**The `description`/`vlm_description` split, and the rename behind it**:
this column used to be named `description` and held Florence-2's raw
caption directly. `enrich.py`'s LLM-composed rewrite needed its own place
to live without losing "has Florence-2 run" as a free side effect of a
single column, so the original column was renamed to `vlm_description` and
a fresh `description` added in its place. `database.py`'s `init_db()` and
`db/create_tables.sql` both run a guarded `DO $$ ... $$` block that renames
a pre-existing `description` column to `vlm_description` (preserving its
data) only if `vlm_description` doesn't already exist — a no-op against a
database that's already past this point, or one created fresh after it
(which gets both columns directly from `CREATE TABLE`). Unlike the
`tag_source`/`thumbnail` backfills below, there's nothing to backfill into
the new `description` column itself — it's simply `NULL` until
`enrich.enrich_description` runs for that photo, same as a column added for
the first time ever.

**Re-detection also wipes tags**: because `replace_faces` deletes and
reinserts with fresh `id`s, a photo whose content changes (triggering a
full Florence-2 re-detection) loses any `person_id`/`thumbnail`/
`tag_source`/`match_confidence` tags its old faces had — manual or auto,
there's no attempt to match an old face row to its replacement by
position/overlap. Accepted as a consequence of the existing
wipe-and-redetect design, not something tagging tries to preserve across
— a later "Refresh Faces" run will simply re-match it if it's still a
confident match.

## `face_rejections`

A face a user untagged *after* `recognition.py` auto-matched it ("this is
NOT that person"), written by `people.untag_face` only when
`faces.tag_source = 'auto'`. A manual untag records nothing. It exists
because the `faces` row can't carry the memory: untagging clears it, and a
re-detect gives every face a new `id`. So the row keeps the crop, and
`recognition.py` embeds it as a negative example (`_rejection_embeddings`).

| Column | Type | Nullable | Notes |
|---|---|---|---|
| `id` | `TEXT` | no | Primary key, `uuid4`. |
| `person_id` | `TEXT` | no | The individual this face is *not*. |
| `photo_id`, `x1`, `y1`, `x2`, `y2` | | no | Where the face was; used for the same-box veto (IoU ≥ 0.5). |
| `thumbnail` | `BYTEA` | no | The face crop, copied from `faces.thumbnail`. |
| `match_confidence` | `DOUBLE PRECISION` | yes | The wrong match's cosine score. |
| `rejected_at_threshold` | `DOUBLE PRECISION` | yes | `LUMINARY_FACE_MATCH_THRESHOLD` when it was rejected — scores aren't comparable across threshold changes. |
| `created_at` | `TIMESTAMPTZ` | no | |
| `last_vetoed_score`, `last_vetoed_at` | | yes | The most recent time this row blocked a candidate; `NULL` = never has. Rows that never fire are candidates for pruning. |

**How it's used**: for each candidate, in score order among individuals at
or above `LUMINARY_FACE_MATCH_THRESHOLD`, an individual is skipped
(and the runner-up considered) if the candidate (1) has the same box as one
of that person's rejections in the same photo, (2) has cosine similarity
≥ `LUMINARY_FACE_REJECT_THRESHOLD` (default `0.7`, untuned — see each veto
logged at `INFO` and `last_vetoed_score`) to one, or (3) is at least as
similar to one as to the person's references. Rejections survive
re-detection and "Refresh Faces" (full); they are deleted by
`people.delete_individual`, `storage.delete_photo`/`purge_all`,
`sync._delete_missing`, and `people.tag_face` (manually tagging a face to
the person overrides an overlapping rejection). Indexes:
`idx_face_rejections_person_id`, `idx_face_rejections_photo_id`. No FK, as
elsewhere. Rejections made before this table existed weren't kept.

The management page lists them per individual (`GET /api/individuals/{id}/rejections`, crop at `GET /api/rejections/{id}/thumbnail`) in a collapsed "Unmatched auto-tags" section; `DELETE /api/rejections/{id}` ("Allow matching again") removes the row, so a later match run may tag that face to the person again.

## `individuals`

The catalog of named people faces can be manually tagged as — see
`people.py` / `routers/individuals.py` / `routers/faces.py`. Added to and
tagged from `PhotoModal.jsx`'s right-click-and-hold tag menu (press "f" in
the photo viewer to show face boxes, then right-click-drag one onto a
name); added/renamed/removed, and every tagged face browsed/untagged, from
the management page (`ManagementPage.jsx`, linked from the sidebar).

| Column                      | Type    | Nullable | Description |
|-------------------------------|---------|----------|--------------|
| `id`                          | `TEXT`  | no       | Primary key. A `uuid4` string, generated when the individual is first catalogued (`POST /api/individuals`). |
| `kind`                        | `TEXT`  | no       | `'person'` (default) or `'pet'`; fixed at creation (`PATCH` renames only). Decides which detected boxes can be tagged to this individual — see `faces.kind`. |
| `name`                        | `TEXT`  | no       | Unique (enforced by a `UNIQUE` constraint — `POST`/`PATCH /api/individuals` map a violation to `409`). Freeform, whatever the user typed. |
| `representative_thumbnail`    | `BYTEA` | yes      | A small (160×160 max) JPEG crop of the *most recently* tagged face for this person, manual or auto (`people.tag_face`/`people.crop_face_thumbnail`, also reused by `recognition.py`), cropped from the photo's original bytes using the tagged face's `x1`/`y1`/`x2`/`y2` box. `NULL` until this person has been tagged on at least one face. A quick-reference avatar only (e.g. `PhotoModal.jsx`'s People list) — tagging a second face just overwrites this with the new crop, and when the face it was copied from is untagged, moved to someone else or deleted, another of the person's faces replaces it (manual first) or it becomes `NULL` (`database.repair_representative_thumbnails`, also run by the worker's `backfill` and `faces` steps); the *gallery* of every face ever tagged to this person is `faces.thumbnail` rows via `GET /api/individuals/{id}/faces`, not this column. Excluded from `GET /api/individuals`'s list response the same way `photos.thumbnail` is excluded from `list_photos` — only `GET /api/individuals/{id}/thumbnail` reads this column; the list response exposes a `has_representative_thumbnail` boolean instead. |
| `created_at`                  | `TEXT`  | no       | ISO 8601 timestamp string, same convention as `photos.created_at` — the time the individual was catalogued, not tied to any particular photo. |

### Deleting an individual also untags their faces

`people.delete_individual` clears `person_id`/`thumbnail`/`tag_source`/
`match_confidence` on every face tagged to the individual being deleted
(manual or auto) *before* deleting the `individuals` row — same "no FK, so
clean up explicitly" rationale as `faces.photo_id` above. Those faces
aren't deleted, just untagged back to plain (undetected-identity)
Florence-2 detections.

## `tags` / `photo_tags`

Free-form, whole-photo tagging — see `tags.py` / `routers/tags.py` (tag
catalog CRUD) and `routers/photos.py`'s photo-tag endpoints. Distinct from
`individuals`/`faces` above: a tag describes a photo as a whole (e.g.
"vacation", "favorites"), not a detected face within it, so there's no
bounding box or thumbnail involved — just a many-to-many relationship.
Applied from a right-click checklist menu on a gallery thumbnail
(`PhotoGrid.jsx`) or the "Tags" panel in the photo viewer (`PhotoModal.jsx`);
the catalog itself (create/rename/delete) is managed from the management
page (`ManagementPage.jsx`, linked from the sidebar), which shows each
tag's photo *count* only, never the tagged photos themselves.

### `tags`

| Column       | Type   | Nullable | Description |
|--------------|--------|----------|--------------|
| `id`         | `TEXT` | no       | Primary key. A `uuid4` string, generated when the tag is first catalogued (`POST /api/tags`). |
| `name`       | `TEXT` | no       | Unique (enforced by a `UNIQUE` constraint — `POST`/`PATCH /api/tags` map a violation to `409`). Freeform, whatever the user typed. |
| `created_at` | `TEXT` | no       | ISO 8601 timestamp string, same convention as `individuals.created_at`. |

### `photo_tags`

The join table between `photos` and `tags` — no surrogate `id`, just the
pairing itself.

| Column     | Type   | Nullable | Description |
|------------|--------|----------|--------------|
| `photo_id` | `TEXT` | no       | Logically references `photos.id` (see "No foreign key" under `faces` above — same rationale, enforced in application code instead). Part of the composite primary key `(photo_id, tag_id)`, so tagging an already-tagged photo with the same tag is a harmless no-op (`tags.tag_photo`'s `INSERT ... ON CONFLICT DO NOTHING`) rather than a duplicate row or an error. |
| `tag_id`   | `TEXT` | no       | Logically references `tags.id`. Indexed (`idx_photo_tags_tag_id`) — `tags.list_tags`'s per-tag photo count, and deleting a tag's rows, both filter by it. |

No foreign key, same explicit-cleanup rationale as `faces.photo_id`/
`person_id`: `storage.delete_photo`, `storage.purge_all`, and
`sync._delete_missing` all delete a removed photo's `photo_tags` rows
alongside its `faces` rows, and `tags.delete_tag` deletes a removed tag's
`photo_tags` rows before deleting the `tags` row itself.

## `photo_notes`

Notes people write about a photo (`notes.py`).

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `TEXT` | no | Primary key, a `uuid4` string. |
| `photo_id` | `TEXT` | no | Logically references `photos.id`. Indexed. No foreign key: deleting or purging a photo deletes its notes explicitly. |
| `author_subject` | `TEXT` | no | The author's principal subject (the SSO `sub`, or `editor`/`admin` for a shared password). Decides who owns a note; never sent to clients. |
| `author_name` | `TEXT` | no | Display name when the note was written. |
| `body` | `TEXT` | no | Plain text, at most 4000 characters. |
| `created_at` | `TIMESTAMPTZ` | no | When added. |
| `updated_at` | `TIMESTAMPTZ` | yes | Last edit; `NULL` if never edited. |

Each note is also searchable by meaning: one `photo_embeddings` row per sentence with
`source_type = 'N'` and `source_id` the note's id (description rows are `'D'`, with no
`source_id`). Editing or deleting a note removes its rows at once.

## `albums` / `album_photos` / `album_tags` / `album_individuals`

Albums are named, **dynamic** views of the library. Nothing about an album's
contents is stored except its *rules*; `albums.member_ids` computes the photo
list every time an album is opened (`GET /api/albums/{id}/photos`, and the
`photo_count` on `GET /api/albums`). All four tables are Postgres-only — albums
never touch the photos backend.

### `albums`

| Column             | Type   | Nullable | Description |
|--------------------|--------|----------|--------------|
| `id`               | `TEXT` | no       | UUID primary key. |
| `name`             | `TEXT` | no       | Unique (a duplicate is a `409`). |
| `date_from`        | `DATE` | yes      | Inclusive lower bound on the photo's own date (`left(photos.created_at, 10)`; no time zone is applied). `NULL` = no lower bound. |
| `date_to`          | `DATE` | yes      | Inclusive upper bound; `NULL` = no upper bound. Must not be before `date_from`. |
| `tag_match`        | `TEXT` | no       | `any` (default) or `all`: how several `album_tags` combine. |
| `individual_match` | `TEXT` | no       | `any` (default), `all` or `always`: how several `album_individuals` combine. `always` is `any`, and the photo also stays despite exclusions. |
| `parent_id` | `TEXT` | yes | The album whose rules this one inherits (see Inheritance below). Never forms a loop. |
| `rotation_minutes` | `INTEGER` | no    | How long a remote display shows each image from this album (default `15`, 1–1440). Returned as seconds in `X-Luminary-Display-Seconds` by `GET /api/remote/album/image`. |
| `is_default` | `BOOLEAN` | no    | The album the web UI opens the gallery on when the page first loads (default `FALSE`). At most one row is `TRUE` (partial unique index `idx_albums_one_default`); `PATCH {"is_default": true}` moves it, `false` clears it. |
| `is_internal` | `BOOLEAN` | no | Internal album, e.g. one that only feeds a tablet display (default `FALSE`). Left out of the web sidebar and of `GET /api/albums` unless `include_internal=true` (so the iOS app never lists it); still on the Albums page. Never also the default: setting it clears `is_default`. Not inherited by sub-albums. |
| `transition` | `TEXT` | no (`fade`) | How a remote display changes slides: `fade`, `fade_through_black`, `slide`, `zoom` or `random`. Returned in `X-Luminary-Transition` by `GET /api/remote/album/image`. |
| `created_at`       | `TEXT` | no       | ISO timestamp. |

### `album_tokens`

Remote-access tokens: a phone/tablet display sends one as `Authorization: Bearer <token>` to
`GET /api/remote/album/image` and gets a random still image from that album.

| Column         | Type   | Nullable | Description |
|----------------|--------|----------|--------------|
| `token`        | `TEXT` | no       | Primary key, so unique across all albums. 16–128 characters of `A-Za-z0-9_-`; random (`secrets.token_urlsafe(24)`) unless the admin typed one. Stored as given, not hashed, so it can be shown and edited. |
| `album_id`     | `TEXT` | no       | The one album it opens. Indexed. |
| `label`        | `TEXT` | yes      | Free text ("kitchen tablet"), up to 100 characters. |
| `created_at`   | `TEXT` | no       | ISO timestamp. |
| `last_used_at` | `TEXT` | yes      | ISO timestamp of the last successful request; `NULL` = never used. |
| `is_default`   | `BOOLEAN` | no    | Exactly one row per album (partial unique index): created with the album, or on the first token listing for albums that predate it. Its text and label can be edited (that is how it is regenerated) but `DELETE` is `409`. The web display link (`/display#token=…`) uses it. |

### Membership

The union of three independent sources:

1. `album_photos(album_id, photo_id)` — photos added by hand (the gallery's
   right-click "Add to album…"). Only these can be removed from the gallery.
2. `album_tags(album_id, tag_id, mode)` with `mode = 'include'` (the default)
   — photos with *any* (or, `tag_match = 'all'`, *every*) of those tags in
   `photo_tags`. A tag is either included or excluded (the primary key is
   still `(album_id, tag_id)`); the API exposes the two as `tag_ids` and
   `excluded_tag_ids`.
3. `album_individuals(album_id, individual_id, mode)` with `mode = 'include'`
   (the default) — photos with a face tagged to any (or every) of those
   individuals in `faces.person_id`. As with tags, `mode = 'exclude'` excludes
   instead; the API exposes `individual_ids` and `excluded_individual_ids`.

If a date range is set it then filters the **whole** union, manual picks
included, and a photo with no date never satisfies it. Then every photo
carrying any excluded tag or individual is removed, manual picks
included, **except that an included tag wins**: a photo selected by the tag
rule (any or, with `tag_match = 'all'`, every included tag) stays despite
excluded tags and individuals. Included individuals get the same priority only with
`individual_match = 'always'`, and the date range still applies. With none of the three sources, an album with a date range and/or
exclusions starts from every photo: only a range is every photo in it,
only an excluded tag is the whole library minus that tag. An album with
nothing is empty.

### Inheritance

An album with a `parent_id` also gets the parent's tag, individual and date
rules (and the grandparent's, and so on). Rules are merged root first, so the
nearer album wins a conflict:

- a tag or individual the child includes or excludes replaces what it
  inherited for that same one;
- the child's `tag_match` / `individual_match` applies if it includes anything
  of that kind itself, otherwise the inherited choice does;
- each end of the child's date range replaces the inherited end, and drops an
  inherited other end it would contradict.

For exclusions, an included tag wins over one set at the same level or further
up the chain, so a child's included tag beats a parent's exclusion, while a
child's exclusion still removes photos selected only by inherited tags. An
inherited exclusion still removes photos the child includes through a person,
unless the match is `always`.
Manual picks, slideshow settings, tokens and
`is_default` are not inherited. The child's own manual picks are never removed
by rules it only inherits, and adding one does not narrow an inherited
date-only or exclusion-only album to just the picks. An album others inherit
from cannot be deleted (`409`).

No foreign keys, same explicit-cleanup rationale as `photo_tags`:
`storage.delete_photo`/`purge_all` and `sync._delete_missing` delete a removed
photo's `album_photos` rows, `tags.delete_tag` its `album_tags` rows,
`people.delete_individual` its `album_individuals` rows, and
`albums.delete_album` all of an album's rows (tokens included).

## `homes` / `trips` / `trip_photos` / `trip_exclusions`

Trip detection — see `trips.py` (storage, reconciliation, job) and
`trip_detection.py` (the pure algorithm), and the README's "Trips" section.
A trip is a run of photos that have **both** `created_at` and
`latitude`/`longitude` and were taken away from home. No foreign keys, same
explicit-cleanup rationale as `faces`: `storage.delete_photo`,
`storage.purge_all` and `sync._delete_missing` delete a removed photo's
`trip_photos`/`trip_exclusions` rows.

### `homes`

Where the user lives. Auto-detected per calendar year (`source = 'auto'`,
`confirmed = FALSE`; replaced on every run) or entered/confirmed by the user
(never touched by detection, and if any exist they are the only homes used).

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `TEXT` | no | Primary key, `uuid4`. |
| `name` | `TEXT` | yes | Display name (city/state/country, or "Home"). |
| `latitude`, `longitude` | `DOUBLE PRECISION` | no | Centre. |
| `radius_km` | `DOUBLE PRECISION` | yes | `NULL` uses `LUMINARY_TRIP_HOME_RADIUS_KM`. |
| `start_date`, `end_date` | `TEXT` | yes | `YYYY-MM-DD` range this home was in force; `NULL` is unbounded. A photo outside every range uses the nearest. |
| `country`, `state`, `city` | `TEXT` | yes | Most common place among geocoded photos there. Display only. |
| `source` | `TEXT` | no | `auto` or `manual`. |
| `confirmed` | `BOOLEAN` | no | Default `FALSE`. |

### `trips`

| Column | Type | Nullable | Description |
|---|---|---|---|
| `id` | `TEXT` | no | Primary key, `uuid4`. |
| `name` | `TEXT` | no | Auto-generated ("Italy, May 2019") unless `name_source = 'manual'`. |
| `name_source`, `cover_source`, `source` | `TEXT` | no | `auto` or `manual`. Detection regenerates only `auto` values. |
| `kind` | `TEXT` | no | `trip` (two or more calendar days) or `outing` (one day). |
| `status` | `TEXT` | no | `active`, or `dismissed` — a tombstone that keeps `start_at`/`end_at` so detection doesn't recreate it. |
| `start_at`, `end_at` | `TEXT` | yes | First/last member's wall-clock time (ISO 8601, no zone). |
| `cover_photo_id` | `TEXT` | yes | Logically `photos.id`. Auto: the middle photo by time that has a thumbnail. |
| `edited` | `BOOLEAN` | no | Set by any manual change. Detection never deletes an edited trip. |
| `created_at`, `updated_at` | `TEXT` | no | ISO 8601 UTC. |

### `trip_photos`

`photo_id` is the **primary key**: a photo is in at most one trip. `trip_id`
is indexed. `membership` is `auto` (detection may release it when the photo
stops qualifying) or `manual` (never released by detection).

### `trip_exclusions`

Primary key `(trip_id, photo_id)`: a photo a user removed from a trip, which
detection will not put back into that trip.

### Editing

Edits (`trips.py`) run in one transaction under the rebuild's advisory lock
and set `trips.edited`. Adding photos by hand upserts `trip_photos` with
`membership = 'manual'` (moving them from another trip and leaving a
`trip_exclusions` row there); removing deletes the row and records an
exclusion. **Dismissing keeps the trip's `trip_photos` rows** and sets
`status = 'dismissed'`: those photos are then never reassigned and any
detected run touching them is skipped, and restoring just flips `status` back.
Merge keeps the trip with the earliest `start_at`; split moves the photos at or
after a date to a new trip.

### Reconciliation

A rebuild runs in one transaction under a Postgres advisory lock. Detection
may create trips and extend them with photos not in any trip; it never moves
a photo between trips, merges, splits, or recreates a dismissed trip. An
unedited auto trip left under `LUMINARY_TRIP_MIN_PHOTOS` is deleted.

## Automatic face recognition ("Refresh Faces")

`recognition.py` (the worker's `faces` step)
auto-assigns `faces.person_id` to other faces by embedding similarity
against the faces a user has already manually tagged for that individual
— the goal is one manual tag per person, not one per photo. It never
detects faces itself (Florence-2/`sync.py` already did that); it only
decides *whose* face an already-detected, still-untagged box is. Uses
facenet-pytorch's `InceptionResnetV1(pretrained="vggface2")` for
embeddings — a torch-native model, deliberately not DeepFace (which would
require TensorFlow, a second multi-GB ML framework, alongside the torch/
transformers stack Florence-2 already needs — see `requirements.txt`'s
comment on the `facenet-pytorch` line).

Two invariants worth knowing if you're touching this code:

- **Never overwrites an existing tag.** Matching only ever writes to faces
  with `person_id IS NULL`; a manual correction can never be clobbered by
  a later run, and an incremental run is cheap/idempotent after the first
  pass.
- **Reference embeddings come only from `tag_source = 'manual'` faces.**
  An auto-matched face is never itself used as a reference for future
  matches — otherwise one bad match could compound into more bad matches.

The worker's `recheck` step (`face_recheck.py`) re-scores `tag_source = 'auto'`
faces and only reports which would now be moved or removed. See `docs/worker.md`.

A manual change of an `'auto'` tag to someone else records a
`face_rejections` row for the old individual, as removing it does.

A user can **confirm** auto tags (`POST /api/faces/confirm`, the Faces page).
This sets `tag_source = 'manual'` and `match_confidence = NULL`, so the face is
from then on an ordinary manual tag, reference embeddings included, and deletes
that individual's overlapping `face_rejections`. The `UPDATE` itself is limited
to `tag_source = 'auto' AND person_id = <that individual>`, so a manual tag is
never written to.

`start_refresh(full=...)` has two callers with two very differently-scoped
behaviors. `sync.py`'s post-sync trigger passes the default, `full=False`:
incremental, candidates are only still-untagged (`person_id IS NULL`)
faces, existing faces/tags are left completely alone.

The standalone "Refresh Faces" **button** (`routers/faces.py`) passes
`full=True`, which is a bigger, deliberately destructive operation: the
premise (per whoever clicks it) is that `LUMINARY_FACE_DETECTION_
THRESHOLD`/`LUMINARY_FACE_MIN_SIZE` just changed, so every existing face
*box* — not just its tag — was detected under settings that no longer
apply. Before matching starts, `_redetect_photo_faces` re-runs
`face_detection.detect_faces` for every already-indexed photo against the
*current* settings and replaces that photo's faces (`storage.
replace_faces`, which deletes-then-reinserts with fresh ids — the exact
same "re-detection also wipes tags" behavior `sync.py`'s own content-change
path already has, just triggered by a settings change instead of a file
change). That means a full refresh discards *every* tag in the library,
manual or auto, along with the stale boxes — a box detected under the old
sensitivity may not be the same face (or exist at all) under the new one,
so a tag pointing at it is exactly as stale. `face_detection.
ensure_configured()` is checked once, up front, before any photo is
touched, so a missing torch/facenet-pytorch dependency fails the whole
run before wiping anything, rather than discovering it photo-by-photo
after some faces are already gone. This is a confirmed, deliberate
trade-off: after a full refresh, every individual needs at least one face
manually re-tagged again before `_reference_embeddings` has anything to
match future candidates against.

No embeddings are persisted anywhere — every run recomputes reference
embeddings (from `faces.thumbnail` rows already in the database, no need
to re-fetch originals for those) and re-embeds/re-compares every
currently-untagged face from scratch. The match threshold
(`LUMINARY_FACE_MATCH_THRESHOLD`, default `0.4`, a cosine similarity) is
read via `config.get_face_match_threshold()`.

**Tuning the threshold**: `InceptionResnetV1`'s output is confirmed
L2-normalized (`.norm()` ≈ 1.0), so cosine similarity is a valid metric
here, but there's no reliable published "same person" cosine cutoff for
this specific model/weights the way there is an L2-distance threshold for
the original FaceNet paper's own embeddings — `0.4` is a starting point,
not a verified-correct value (an earlier default of `0.6` turned out too
strict in practice: real same-person matches scored below it and were
silently skipped, so a run completed having matched nothing despite
plenty of eligible photos). If a run matches 0 faces, `_run_refresh` logs
the single closest unmatched candidate's actual score at `INFO` — naming
the photo's *filename* and the individual's *name* (via
`_individual_names()`), not `face_id`/`person_id` UUIDs, so there's
actually something to go look at — that number, from your own library, is
what to tune `LUMINARY_FACE_MATCH_THRESHOLD` against, not a value to
guess. `LUMINARY_LOG_LEVEL=DEBUG` additionally logs every candidate's
best-match score the same way.

If real same-person pairs keep scoring low even after tuning, suspect the
crop itself before the threshold: candidates are Florence-2's generic
object-detection box with no face-alignment step (no eye/landmark-based
rotation/scaling) before embedding — `recognition.py` deliberately skips
facenet-pytorch's own `MTCNN`, which normally provides that alignment as
part of detecting+cropping (see its module docstring). A loose or
off-center box can suppress genuine similarity scores across the board.

## `photo_embeddings`

One row per embedded text snippet of a photo (1-many with `photos`; no FK,
rows are deleted explicitly by `storage.delete_photo`/`purge_all`/
`sync._delete_missing`). Today that's one row per sentence of
`photos.description`.

| Column           | Type           | Nullable | Notes |
|------------------|----------------|----------|-------|
| `id`             | `TEXT`         | no       | Primary key (UUID). |
| `photo_id`       | `TEXT`         | no       | The owning photo (indexed). |
| `source_type`    | `TEXT`         | no       | What the text came from: `'D'` = description. |
| `sentence_index` | `INTEGER`      | no       | 0-based sentence number within the source. |
| `sentence_text`  | `TEXT`         | no       | The sentence. |
| `embedding`      | `vector(1024)` | yes      | `embeddings.embed_text` of the sentence; HNSW index (cosine). Added separately from the table so a server without pgvector still has the table; `NULL`/absent then. |

`embeddings.embed_description` replaces a photo's `'D'` rows wholesale each
time its description changes. Search scores a photo as its best-matching
sentence; "similar photos" averages, over the source photo's sentences, the
best match in each candidate. This replaced `photos.description_embedding`;
run "Refresh Descriptions" to re-embed after migrating.

## Similarity search (description embeddings)

`embeddings.py` (`GET /api/photos/{id}/similar`, `storage.
find_similar_photos`) finds photos whose `description` *reads* most like
a given photo's, via the per-sentence `photo_embeddings` table and pgvector's
cosine-distance operator (`<=>`). Unrelated to `recognition.py` above —
that matches *faces* by image embedding similarity; this matches *photos*
by embedding the LLM-composed `description` text, not the image itself.

Embeds with a **local** Hugging Face sentence-embedding model
(`LUMINARY_EMBEDDING_MODEL`, default `BAAI/bge-large-en-v1.5`), run
in-process via `sentence-transformers` — deliberately *not* a call to an
OpenAI-*compatible* embeddings endpoint, unlike `enrich.py`'s description
rewrite above: a self-hosted `LUMINARY_OPENAI_BASE_URL` may expose chat
completions only, with no embeddings endpoint, or one backed by a
different, incompatible model than whatever generated the embeddings
already stored here. At this model's native 1,024 dimensions, the column
is declared `vector(1024)` — pgvector's plain type, whose HNSW/IVFFlat
index cap is 2,000 dimensions, comfortably covers it with no need for
`halfvec`'s 16-bit-float tradeoff (which the previous, higher-dimension
OpenAI `text-embedding-3-large` choice required). See `embeddings.py`'s
own module docstring for the full reasoning, including what to do if you
swap in a different embedding model.

`embeddings.embed_description(photo_id)` is called from the *end* of
`enrich.enrich_description` — every one of that function's own call sites
(a sync's first description, "Refresh Faces" auto-tagging,
and the "Refresh Descriptions" bulk job) therefore
also keeps `photo_embeddings` current, automatically, with no
separate trigger of its own. Best-effort, same shape as `description`
itself: a failure (missing config, network error) leaves
the photo's existing `photo_embeddings` rows as they were rather than
clearing them, and never fails the enrichment it's attached to.

**Requires the pgvector extension to be installed on the Postgres server**
— something SQL alone can't do (the extension's own files need to be
present at the OS level first; see `db/create_extensions.sql`'s header
comment for how, and the README's "Database" section for the full
`make db`/`make db-create` picture). `database.py`'s `init_db()` attempts
`CREATE EXTENSION IF NOT EXISTS vector` itself as a best-effort
convenience, but commonly needs superuser privilege the app role may not
have — if it's missing, `photo_embeddings.embedding`/its index simply don't
get created, logged once at `WARNING` on startup, and every other table/
column in `photos`/`faces`/`individuals` still works normally.
`storage.find_similar_photos` degrades the same way (returns `[]`,
logged, rather than a `500`) if the column doesn't exist when queried.
