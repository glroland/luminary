# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Luminary is a simple photo browser: index an existing, externally-managed
photo library, browse it in a gallery, view full-size.

**Hard invariant: the API never writes to, creates in, or deletes from the
configured photos backend (`LUMINARY_PHOTOS_URI`), under any circumstance.**
There is no upload endpoint that writes a file there (`POST /api/photos`
always returns `403`), and `DELETE /api/photos/{id}` only removes the
Postgres row — it never touches the source file. This is intentional and was an
explicit, direct requirement, not an incidental design choice — treat any
change that would add a write/delete/mkdir call against that backend as a
regression to flag, not a reasonable refactor. See storage.py's and sync.py's
module docstrings and README's "Data safety" section. The only way photos
enter the index is the worker's `sync` step scanning what's already there.

**Hard invariant: the slideshow API (`/api/remote/*`, contract in
`docs/slideshow-openapi.json`) does not change.** Its clients (the Android
slideshow app and other remote displays) are difficult or impossible to update;
this is an explicit, direct requirement. Never edit that file, never run `make
openapi-slideshow`, and never change its tests to make a change pass, unless the
user explicitly asks for a slideshow contract change. The rule covers behaviour
the spec can't express too: Bearer-header token auth and the token format, the
response always being JPEG, the meaning of `exclude`/`max_width`/`max_height`/
`max_dimension`, the `X-Luminary-*` headers and `204` on an empty album
(`api/tests/test_remote.py`). Watch indirect routes into it: `albums.TRANSITIONS`,
`albums.py` token/membership code, `storage.render_for_display`, `auth.py`'s
token throttle, `web/nginx.conf.template` and the Helm Route. If a task seems to
need such a change, stop and say so.

Three independently deployable pieces, each its own container image (the
first two deployed together via Helm/ArgoCD on OpenShift; the worker is run
from a shell script, never by Kubernetes — see "The worker" below):

- **`web/`** — React SPA (Vite). In production, served as a static bundle by
  unprivileged nginx, which also reverse-proxies `/api/*` to the API service
  so the browser only ever talks to one origin.
- **`api/`** — FastAPI service. Photo metadata + generated thumbnails in
  Postgres (a remote server managed independently of this repo's Helm
  chart/ArgoCD app — see `db/` and the README's "Database" section);
  originals are read from wherever `LUMINARY_PHOTOS_URI` points (a PVC/NFS
  mount in the cluster, or S3/SMB/HTTP) and never written back to.

- **worker** (`api/Containerfile.worker`, entrypoint `app/worker.py`) — every
  long-running background job, run once from the command line and then exit.

`web/` and `api/` only know about each other through the `/api` HTTP
contract — no shared code, no shared types. The worker shares `api/src/app/`
with the API (same modules, separate requirements and image).

## The worker (background jobs)

**The API runs no background job and holds no job state** (goal: it scales
horizontally), with one deliberate exception: the duplicate search
(`duplicates.py`, Manage page's "Identify Duplicates"), whose progress and
finished CSV are still in the memory of the replica that ran it. Everything else
— `backfill`, `sync`, `locations`, `trips`, `pets`, `faces`, `descriptions` — is
a step of `python -m app.worker [step ...] [--full] [--rescan] [--keep-going]
[--list]`. **Runs are incremental** (explicit requirement: a run with nothing
  new does no model work): `locations` looks up only photos with no location
  (`geocode_done`), `descriptions` rewrites only missing or out-of-date ones
  (`photos.description_facts_hash`), notes and face crops are embedded once.
  `--rescan` (needs `backfill`, `locations`, `pets` or `descriptions` named)
  redoes everything. Each step logs its pending count first. Run through `bin/luminary-worker.sh` (which runs the image and
propagates its exit code; any arguments go straight to the container, none =
the whole chain). There are **no** `/api/sync`, `/api/*/refresh` or
`/api/*/refresh/status` routes any more, and no Refresh buttons on the Manage
page; do not add either back.

- Default chain order: `backfill, sync, locations, trips, pets, faces,
  descriptions` (`worker.DEFAULT_CHAIN`). Sync no longer chains face matching
  itself (the old `_trigger_face_refresh` is gone); the worker's `faces` step
  does. `--full` (destructive) is refused unless `faces` is named, and
  `--rescan` unless one of the steps it applies to is. **`faces` never changes an
  existing tag** (explicit requirement, after an automatic re-check overwrote a large
  amount of tag data). `recheck` (not in the default chain, `face_recheck.py`) only
  reports auto tags that would now move or be removed. A failed step stops the chain unless `--keep-going`.
- Exit codes are a contract for schedulers: 0 ok, 1 step failed, 2 usage, 3 done
  but `sync.failed > 0`, 75 another worker holds the lock, 128+n signal.
  `tests/test_worker.py` pins them.
- One worker at a time: a Postgres `pg_try_advisory_lock` on a dedicated
  connection (not the pool, so the "no session state" rule for the API's pool
  doesn't apply). Inside the process the job modules are unchanged: `start_*()`
  claims the in-process `jobs.py` slot, runs in its own thread, and the worker
  polls `progress.snapshot()` (logging every `LUMINARY_WORKER_PROGRESS_SECONDS`).
  SIGINT/SIGTERM call `jobs.request_cancel()`; the job stops at its next
  checkpoint (cancelled sync still skips `_delete_missing`).
- `backfill_data()` (see below) runs as the worker's first step, not in the API
  lifespan. A home change (`trips.rebuild_after_home_change`) rebuilds trips
  inline in the request instead of starting a job.
- Images: `api/Containerfile` (no ffmpeg, no facenet-pytorch; torchvision is installed only because timm needs it, pinned to match torch, models:
  Florence-2, embedding, reranker) and `api/Containerfile.worker` (ffmpeg, face
  and pet models, no reranker/uvicorn/mlflow). Requirements are split
  (`requirements.txt` / `requirements-worker.txt`; dev installs both);
  `download_models.py [api|worker|all]` picks the model list. The API still
  loads torch for semantic search, rerank, `locate_object` and the embedding on
  tagging — it is slimmer, not torch-free.
- Tests drive the jobs through the modules (`conftest.py`'s `sync_and_wait` etc.
  call `start_*()` and poll `progress`), since the routes are gone.

## Commands

```bash
make install     # creates target/venv, installs web/node_modules, downloads models to target/model-cache
make install-models # just the model download (api/download_models.py, shared with api/Containerfile)
make test        # pytest (api) + vitest (web)
make test-api    # target/venv/bin/python -m pytest api/tests -v
make test-web    # cd web && npm run test
make lint        # eslint on web/src (no Python linter configured)
make run-api     # uvicorn --reload on :8080 (PYTHONPATH=api/src)
make run-web     # vite dev server on :5173, proxies /api -> :8080
make build       # builds luminary-api, luminary-worker and luminary-web container images
make build-worker # just the worker image (api/Containerfile.worker)
make run-worker ARGS="sync trips" # the worker locally, against the dev database (no ARGS = whole chain)
bin/luminary-worker.sh [step ...] # runs the worker container; exit code = result (see "The worker")
make db          # provisions the Postgres database + role + tables (db/)
make db-recreate # drops and recreates them
make db-drop     # drops them
make db-update   # applies db/update.sql's schema change in place, then clears it (no drop/rebuild)
make eval-chat BASE_URL=... MODEL=... # evals/: scripts chat requests against a model endpoint, scores tool choice (tag-first etc.); change a chat tool description or the model -> rerun
make eval-selftest # checks the eval harness against scripted mock models
make openapi     # regenerates docs/openapi.json from the FastAPI app (commit it)
make openapi-check # fails if docs/openapi.json is stale or the slideshow API changed
make openapi-slideshow # rewrites the frozen slideshow spec -- only when explicitly asked
make helm-lint   # helm lint deploy/helm/luminary
make helm-template
make clean       # rm -rf target/ (+ web/node_modules, web/dist)
```

Single test, api: `target/venv/bin/python -m pytest api/tests/test_photos.py::test_name -v`

Single test, web: `cd web && npx vitest run src/App.test.jsx -t "test name"`

There's no `api` virtualenv activation step baked into other targets —
`run-api` and `test-api` call `target/venv/bin/python`/`uvicorn` directly, so
run commands the same way instead of assuming an activated venv.

All local run/build artifacts — the venv and the pytest cache (`cache_dir`
in `api/pyproject.toml`) — live under `target/` at the repo root
(gitignored), so `make clean` is just `rm -rf target/`. Photo metadata lives
in a separate, remote Postgres (`LUMINARY_DATABASE_*`, provisioned via
`make db`/`db/` — see the README's "Database" section) rather than under
`target/`. The one exception to the `target/` rule is `web/node_modules`/
`web/dist`: left in `web/` rather than moved under `target/`, since
`web/Containerfile`'s container build (`COPY --from=build /app/dist ...`)
expects `dist` there and Node's module resolution requires `node_modules`
to live alongside `package.json` — both are still covered by `make clean`
explicitly, just not by the `target/` rename.

## Authentication and authorization

Design: `docs/security.md` (read it before touching auth). Three roles ordered
`guest` < `editor` < `admin`: `guest` (read-only browsing, incl. chat), `editor`
(a guest plus correcting face tagging only: `POST`/`DELETE /faces/{id}/tag`, `POST /faces/confirm`,
`GET /individuals/{id}/faces`, `GET /faces/{id}/thumbnail`; **never** creating
individuals/groups, which stays `admin`; optional `LUMINARY_EDITOR_PASSWORD`),
and `admin` (everything, incl. Manage and all jobs). `LUMINARY_AUTH_ENABLED` off (the local default) means every request is
an admin; Helm turns it and `LUMINARY_GUEST_MODE_ENABLED` on. `LUMINARY_GUEST_HOSTS` (Helm `guestHosts`)
limits guest mode to the listed hostnames (`auth.guest_allowed`; the name comes from the edge
proxy's `X-Luminary-Host` first, since Traefik rewrites `X-Forwarded-Host`). Passwords
(`LUMINARY_ADMIN_PASSWORD`, optional `LUMINARY_GUEST_PASSWORD`) and
`LUMINARY_SESSION_SECRET` come from the `luminary-auth-credentials` Secret
(`deploy/create-secrets.sh`); `auth.validate_config()` refuses startup when
auth is on and they're missing/weak.

- **SSO (Keycloak)**: `LUMINARY_AUTH_MODE` = `off` | `password` | `oidc` (unset follows
  `LUMINARY_AUTH_ENABLED`; `get_auth_enabled()` is just `mode != "off"`). In `oidc` mode
  `oidc.py` + `/api/auth/oidc/{login,callback,logout}` (all `PUBLIC` in `ROUTE_POLICY`)
  run the code+PKCE flow server-side, validate the ID token, map the groups claim to the
  highest role (none = 403, never guest) and issue the **same** session cookie
  (`provider: "oidc"`); `POST /auth/login` is 404 and the shared passwords are unused.
  The flow's state cookie is `SameSite=Lax` (cross-site callback), the session cookie
  stays Strict. Cookie `Path` and the redirect URI follow `X-Forwarded-Prefix`/
  `LUMINARY_PUBLIC_URL`. The web shows an SSO button when `methods` has `oidc`; sign-out is
  a navigation to `/api/auth/oidc/logout`. "Change password" (SSO users) navigates to
  `/api/auth/oidc/change-password`: the login flow plus Keycloak's `kc_action=UPDATE_PASSWORD`,
  returning with `?password=updated|failed`. Luminary never handles the password.
  Setup checklist: docs/security.md.
- `auth.py`: `Principal`, `AuthProvider` (v1 `PasswordProvider`; OIDC would be
  a second provider issuing the *same* signed session cookie), HMAC cookie
  sessions, login throttle, and `ROUTE_POLICY` — the single table of
  `(method, path) -> public|user|editor|admin` enforced by the app-level dependency
  `enforce_policy`. **A route missing from the table is refused (fail
  closed).** Adding any route means adding its policy; `tests/test_auth.py`
  fails if the table and the app disagree or a non-GET route isn't
  admin-only (allowlist: login, logout, chat, face tag/untag/confirm, album writes). Everything the Manage page
  reads is admin-only too; the sidebar's guest-readable data has its own
  endpoints (e.g. `GET /individuals/{id}/photos` — ids only — vs the admin-only
  `/faces`). A handler can narrow further with `auth.require_admin(request)`
  (`GET /trips?status=dismissed`). `GET /about` gives a guest only version/year.
- **Chat tools**: the principal's role is threaded
  `routers/photos.py -> chat.ask_events(role=) -> _Turn.role`; every tool must
  be declared in `chat._TOOL_ROLES` (undeclared = refused, `None` role = guest),
  offered tools are filtered by role and the role is re-checked in
  `_run_tool_call`. Never take a role from the message/history/tool arguments.
  A tool that mutates anything must be `auth.ADMIN`.
- Web: `web/src/auth.jsx` (`AuthProvider`/`useAuth`; with no provider the
  context is an open admin session, which is what component tests get).
  `isAdmin` hides Manage, tag/trip/rotate controls and job polling; `isEditor`
  (editor or admin) gates face tagging in `PhotoModal.jsx` and the header's
  "Faces" button, which opens `FacesPage.jsx` (view `"faces"`: each existing
  individual's faces with confirm (see "Confirming auto tags") and remove, and "Add faces" listing photos with unmatched
  faces, which open in the viewer with the face boxes already on; no create/
  rename/delete/group controls);
  `LoginScreen` replaces the app when sign-in is required. GUI checks are
  convenience only — the API is the authority.

- **Photo notes** (`notes.py`, `routers/notes.py`, `PhotoNotes.jsx`): `photo_notes`
  rows, Postgres only. Reads are `USER`; writes are `USER` in `ROUTE_POLICY` (and in
  `NON_ADMIN_MUTATIONS`) with the real rule in `notes.py`: SSO users of any role and
  editor/admin add; anonymous and shared-password guests only read; editor/admin change
  any note, others only their own (`author_subject`). The viewer shows nothing but
  "+ Add note" until a note exists (explicit choice: few photos have notes); the gallery
  badges noted photos (`GET /api/notes/photos`). Deleting photos must delete their notes.
  **Search**: text search covers note text and author; each note's sentences are also
  `photo_embeddings` rows (`source_type 'N'`, `source_id` = note id), written in a
  background task on save (the deliberate exception to "no model work on tagging") and
  re-embedded by the worker's `backfill` step. The reranker takes the best of the
  description and each note; "similar photos" uses descriptions only. Chat's `get_notes`
  reads notes by author and/or photo. Notes are never folded into `description`.

- **Albums** (`albums.py`, `routers/albums.py`, `web/src/components/AlbumHeader.jsx`,
  the sidebar's "By Album"): named, *dynamic* views — see `docs/database-schema.md`.
  **Membership is never stored; it is computed in `albums.member_ids` on every open**
  (don't cache it or write a membership table). It is the union of manual picks
  (`album_photos`), tags (`album_tags`, any/all via `tag_match`) and individuals
  (`album_individuals`, any/all via `individual_match`); a date range then filters the
  whole union (manual included, undated photos never match), and *excluded* tags and
  individuals (`mode = 'exclude'` in `album_tags`/`album_individuals`, API
  `excluded_tag_ids`/`excluded_individual_ids`) remove their photos from it
  (manual included), **except that an included tag wins over an exclusion** (and included individuals do too with
  `individual_match = 'always'`; never past the date range; a child's exclusion still beats what is
  merely inherited: `albums._overrides`). With no source, a range and/or exclusions start from every photo
  (a range alone = every photo in it, an exclusion alone = the library minus that tag);
  nothing at all = empty. **Inheritance** (`albums.parent_id`, `albums._effective_rules`): tag,
  individual and date rules merge root first so the child wins conflicts; manual picks and
  slideshow settings are not inherited; inherited rules never remove the child's own picks;
  cycles are `422`, deleting a parent is `409`. `member_ids(conn, album)` resolves it all, so
  never read an album's own rule rows to compute membership. Tag and individual rules are edited both in `AlbumHeader`'s edit
  panel and on `AlbumsPage.jsx` (one `RuleSection` per kind: chips + include/exclude picker). **Writes are `EDITOR_UP`** and are in
  `auth.NON_ADMIN_MUTATIONS`; reads are `USER`. Anything that deletes a photo, tag or
  individual must clean the matching `album_*` rows (no FKs). Web: `App.jsx`'s
  `selectedAlbum` clears/is cleared by every other filter; `albumsVersion` re-fetches
  the ids, and `loadTags()` calls `loadAlbums()` (so does closing the photo modal and
  leaving the Faces page). `PhotoGrid`'s right-click menu opens for editors too, but
  the tag and trip items are admin-only. "Remove from this album" only removes manual
  picks, and **only from `AlbumsPage.jsx`** (view `"albums"`, editor-and-up, the header's
  album button; expand an album -> `GET /albums/{id}/manual-photos` -> ×). The
  gallery's right-click menu deliberately has no remove item (explicit requirement);
  it only adds ("Add to album…", incl. creating one).
  **Remote displays**: `albums.rotation_minutes` (default 15, 1-1440, editor-writable
  through the normal PATCH; edited on `AlbumsPage.jsx`) and `album_tokens` (admin-only
  `/albums/{id}/tokens` CRUD; a token is stored plaintext, globally unique, 16-128 chars
  of `A-Za-z0-9_-`, random unless the admin typed one; `delete_album`/`purge_all` clean
  them). `routers/remote.py`'s `GET /api/remote/album/image` is `PUBLIC` in
  `ROUTE_POLICY` and checks `Authorization: Bearer <token>` itself (never a query param;
  a token never becomes a `Principal` and opens nothing else; its own failure throttle,
  `auth.token_retry_after`, separate from login's). It returns one random
  `media_kind = 'image'` member, **always as JPEG** to save bandwidth (`storage.render_for_display`:
  orientation + rotation, optional `max_width`/`max_height`/`max_dimension` downscale to fit,
  transparency flattened onto black; an untouched JPEG is passed through when re-encoding
  wouldn't shrink it) with `X-Luminary-Display-Seconds`
  (= `rotation_minutes * 60`, read fresh each call) and `X-Luminary-Photo-Id`; `?exclude=`
  avoids a repeat; an empty album is `204` plus the interval header. Server keeps no
  per-device state. Read-only against the photos backend.
  **Default token**: every album has exactly one `album_tokens.is_default` row (partial unique
  index), made in `create_album` and, for albums that predate it, by `list_tokens` (idempotent).
  It can be relabelled or regenerated (PATCH its text) but `DELETE` is `409`
  (`albums.TokenProtected`); listings put it first.
  **Display page** (`web/src/components/DisplayPage.jsx`): `/display#token=<token>`, rendered by
  `main.jsx` *instead of* the app (no `AuthProvider`/login). It polls the endpoint above with a
  Bearer header, crossfades two `<img>` layers, honours the interval/`204`/`401`/`429`, and goes
  full screen on click/`F`. **The token goes in the URL fragment, never `?token=`**: a fragment
  isn't sent to any server, so it stays out of nginx/router logs and Referer, which is why the API
  itself refuses a query param. The link is still a credential (anyone holding it sees the album
  until the token is regenerated/deleted). `AlbumsPage.jsx`'s token rows (admin-only) carry
  "Open display" (`target="_blank"`) and "Copy link" via `displayUrl()`.
  **Internal albums**: `albums.is_internal` (editor-writable via PATCH; a button on `AlbumsPage.jsx`)
  keeps tablet/display albums out of menus: `GET /albums` omits them unless `include_internal=true`
  (the web passes it and filters only the sidebar; the iOS app doesn't). Not access control, not
  inherited, and never also the default (setting it clears `is_default`; setting default is `422`).
  **Default album**: `albums.is_default` (at most one, partial unique index; editor-writable via
  PATCH, which moves the flag). `App.jsx`'s `loadAlbums` selects it on the page's *first* album
  load only (`defaultAlbumAppliedRef`), so later reloads never pull the gallery back to it.

## API architecture (`api/src/app/`)

**OpenAPI specs**: `docs/openapi.json` (core) and `docs/slideshow-openapi.json`
(`/api/remote/*`, frozen: see the invariant above; no path is in both) are
generated from the FastAPI app by `api/export_openapi.py` (never hand-edited).
`make openapi` writes only the core one and fails if the slideshow API differs
from its file. Any other change to a route, request/
response model or the app's title/version must be followed by `make openapi`
and committing the result; `api/tests/test_openapi.py` fails when it's stale.

Request flow: `main.py` wires CORS + the `health`, `photos`, and `sync`
routers under `/api`, with lifespan calling `database.init_db()` on startup.
`routers/photos.py` is thin — all actual work (file I/O, thumbnailing,
Postgres) lives in `storage.py`/`sync.py`:

- Logging: standard-library `logging`, configured once in
  `logging_config.configure_logging()` (called at the top of `main.py`,
  before the app is constructed) via `logging.basicConfig()`, level from
  `LUMINARY_LOG_LEVEL` (default `INFO`). Every module gets its own
  `logger = logging.getLogger(__name__)`. `main.py` also registers a global
  `@app.exception_handler(Exception)` so an unhandled error anywhere is
  always logged with a traceback (`logger.exception`) before the generic
  500 goes out — don't rely on a route handler's own try/except to be the
  only thing standing between a bug and a silent failure. `config.redact_uri()`
  strips embedded credentials (`smb://user:pass@...`) before any URI derived
  from `LUMINARY_PHOTOS_URI` is logged — never log `get_photos_uri()`'s
  return value directly.

- `config.py` reads `LUMINARY_PHOTOS_URI`, `LUMINARY_DATABASE_HOST`/`_PORT`/
  `_NAME`/`_USER`/`_PASSWORD`, `LUMINARY_CORS_ORIGINS` from env **lazily
  per-call** (not cached at import time) specifically so tests can override
  them per-case with `monkeypatch.setenv` — see `tests/conftest.py`'s
  `client` fixture, which points the photos URI at a fresh `tmp_path` per
  test. The database connection itself isn't overridden per test —
  `make test-api` points `LUMINARY_DATABASE_NAME` at the dedicated
  `luminary-unittest` database (separate from `luminary-dev`, which
  `make run-api` uses, and from prod's own `luminary` — see the Makefile
  and README's "Database" section) and the fixture empties the tables
  (`DELETE`, not the much slower `TRUNCATE`) at the start of each test for isolation instead (there's no
  per-test throwaway file the way `tmp_path` gives SQLite).
- `storage.py` is read-only against the photos backend by construction: grep
  it (or the whole `api/` tree) for `"wb"`/`fs.rm`/`fs.makedirs`/`.write(` if
  you're ever unsure — there should be nothing. It resolves
  `LUMINARY_PHOTOS_URI` through [fsspec](https://filesystem-spec.readthedocs.io/)
  (`fsspec.core.url_to_fs`) rather than touching `pathlib` directly — the URI
  can be a bare local path/NFS mount, `s3://`, `smb://`, or read-only
  `https://` (see README's config table). Auth credentials
  (`LUMINARY_PHOTOS_USERNAME`/`_PASSWORD`) are deliberately kept separate
  from the URI and passed to fsspec as kwargs (`url_to_fs(uri, username=...,
  password=...)`) rather than embedded as `smb://user:pass@host/...` — never
  reintroduce the embedded form, it'd put secrets in something that gets
  logged (even redacted, that's a weaker guarantee than never having them
  there) and defaulted in the Makefile/Helm values. They're only forwarded
  for protocols in `_USERNAME_PASSWORD_PROTOCOLS` (currently just `smb`,
  since that's the fsspec backend whose constructor actually takes
  `username`/`password` kwargs) — S3 needs nothing from us (boto3's
  standard credential chain handles `AWS_ACCESS_KEY_ID`/env/IAM role on its
  own); don't add a protocol here without checking its fsspec filesystem's
  actual constructor kwargs first. Originals are read directly from
  wherever they already live under the photos root — there's no app-managed
  subdirectory (an earlier version wrote uploads under `{root}/originals/`;
  that convention is gone along with the upload path it existed for).
  Thumbnails (320x320 JPEG, best-effort via Pillow) are generated at index
  time and stored as a `BYTEA` in Postgres, never written back to the
  backend — this also means thumbnails work on read-only `https://` backends where
  writing a second file wouldn't be possible anyway. The `filename` column
  holds the path *relative to the photos root* exactly as discovered (e.g.
  `vacation/2019/beach.jpg`) — `stream_original` builds the backend path
  directly from it. `created_at` is the photo's own date, in this
  order: EXIF `DateTimeOriginal`/`DateTimeDigitized`/`DateTime`, then the
  XMP packet's date (`_extract_xmp_date` — an iPhone screenshot PNG has
  no EXIF, only XMP), then the file's modification time
  (`storage.file_modified_at`, read from the `fs.info()` result sync
  already has: `mtime` for local/SMB, `LastModified` for S3, nothing for
  plain HTTP; a time in the future is treated as corrupt and ignored).
  If none of those gives a date it is `NULL`; **the index time is never
  used**, and the web UI treats `null` as undated. `sync.py` re-checks a
  row whose `created_at` is `NULL` on every sync (`needs_date`), which is
  also how dates come back after being cleared in the database. And `latitude`/`longitude` come from the
  EXIF GPS IFD when present (`_extract_exif`) — both are best-effort and
  null when EXIF is missing. `location_name` — a short, human-readable
  reverse-geocoded place description derived from that same latitude/
  longitude — is a separate module, `geocode.py` (see its own entry
  below), called from `sync.py`, not `storage.py`/`_extract_exif` itself.
  `delete_photo` only ever issues a `DELETE FROM
  photos` — there is deliberately no filesystem call anywhere near it.
  Because the backend may not be a real filesystem, `routers/photos.py`
  serves originals via `StreamingResponse` over `storage.stream_original`
  rather than FastAPI's `FileResponse` (which requires a local path);
  thumbnails are served as a plain `Response` read straight from the
  database. HEIC/HEIF needs two extra things: Pillow has no HEIF
  decoder of its own, so `app/__init__.py` registers `pillow-heif`'s once
  at package import (process-global — don't re-register per module), and
  since only Safari can display HEIC, `get_photo_original` transcodes
  those (`storage.TRANSCODED_CONTENT_TYPES`/`transcode_to_jpeg`, in
  memory) to JPEG rather than streaming the raw bytes.
  `list_photos`/`get_photo` select an explicit column list
  (`storage.METADATA_COLUMNS`) that excludes the thumbnail blob, so listing
  photos never pulls thumbnail bytes off disk — only `get_thumbnail` does
  that, per photo, on demand. There are no DB migrations (see `database.py`
  below) — `init_db()`'s `CREATE TABLE IF NOT EXISTS` only covers a
  brand-new database; a schema change needs a manual `ALTER TABLE` added to
  both `init_db()` and `db/create_tables.sql` together.
- `backend_connection.py` owns the connection to the photos backend;
  `storage._fs_and_root()` just returns its cached `(fs, root)`. fsspec's SMB
  filesystem connects inside its constructor (DNS, TCP, auth, with retries),
  which made the first photo opened after a start or an idle drop stall with
  a black pane. So: `main.py`'s lifespan calls `backend_connection.start()`,
  which connects on a **background thread** (never inline: a slow server must
  not outlast the liveness probe, same lesson as `backfill_data()`) and, for
  SMB, `stat`s the root every `LUMINARY_PHOTOS_KEEPALIVE_SECONDS` (60; 0 =
  off) to keep the session from idling out and to rebuild it when it has
  dropped. One connect at a time (`_connect_lock`); the cache is keyed on
  URI+credentials so tests that change the env get a fresh connection.
  `storage._with_reconnect` retries a read once after `reconnect()` when
  `is_connection_error` (never for a missing file). Each attempt records its
  steps (resolve, connect, authenticate, verify — the first two are an
  explicit DNS/TCP probe, SMB only) and timings; `GET /api/backend/status`
  (`routers/backend.py`) reports them and never starts a connection itself.
  `PhotoModal.jsx` polls it while the original hasn't loaded and overlays the
  steps only when status is `connecting`/`error` — nothing in a normal open.
  `conftest.py` resets the state per test, stubs the probe and doesn't start
  the thread; `test_backend_connection.py` drives it directly.
- `database.py` hands out a connection per operation from a process-wide
  `psycopg_pool.ConnectionPool` (`LUMINARY_DATABASE_POOL_MIN`/`_MAX`/`_TIMEOUT`;
  a fresh connect per request pegged uvicorn on gallery scrolls, SCRAM hashing
  included). `get_connection()` keeps the old contract: callers commit
  explicitly, anything uncommitted is rolled back before the connection returns
  to the pool. Per-connection state (pgvector's adapter) is set in the pool's
  `configure` callback; **never use session-level state** (`SET`, session
  advisory locks, temp tables) -- it would leak to the next caller (the trips
  lock is `pg_advisory_xact_lock` for this reason). The pool is keyed on the
  connection parameters so tests that change them get a new one. Row factory set to `psycopg.rows.dict_row` so query results
  come back as plain dicts (matching `storage.py`/`sync.py`'s `dict(row)`
  calls, carried over from the pre-Postgres `sqlite3.Row` behavior);
  `init_db()` creates the `photos`/`faces` tables if missing. `init_db()` is
  schema-only (fast, idempotent DDL) and is the only database work the
  lifespan does before the app starts serving; row-level backfills for
  columns added later (`faces.tag_source`, `photos.face_detection_done`)
  live in `backfill_data()`, which is the **worker's** first step (the API no
  longer starts it) and which commits in batches of
  `BACKFILL_BATCH_SIZE`. Don't put a per-row `UPDATE` back in `init_db()`.
  When one ran inline there, a large library's first startup outlasted the
  liveness probe. The pod was killed mid-transaction, the work rolled back,
  and every restart began again from zero: a crash loop. Connection
  parameters come from `config.get_database_host/_port/_name/_user/
  _password()` — a remote server provisioned via `db/`'s SQL (see the
  README's "Database" section and `make db`/`make db-recreate`), not
  something this app stands up itself.
- `sync.py` is the *only* way photos enter the index — it reconciles
  Postgres against whatever `fs.find()` discovers under the photos root (finding
  nothing while the index has rows fails the run and deletes nothing: an unmounted
  share lists as empty), filtered to
  a fixed set of image extensions (`sync.IMAGE_EXTENSIONS`) so non-photo
  files in a real, messy library (sidecar files, `.DS_Store`, etc.) don't
  get indexed as broken photos. Read-only like `storage.py` — see
  the worker's `sync` step (`worker.py`) and the
  README's "Data safety" section. `filename` (the path relative to the
  photos root) is the correlation key between a discovered file and its DB
  row; a file is "unchanged" if its size matches the DB row, "updated"
  (re-extracts width/height/EXIF/thumbnail, same `id`) if the size differs,
  "inserted" (new `id`) if there's no row for that path yet, and any DB row
  whose path wasn't seen in the scan gets its *row* deleted (never the
  file — if it's still there, the next sync re-inserts it).

  `_sync_one_file` runs `ImageOps.exif_transpose()` on the opened image
  *before* reading `.size` or building the thumbnail — camera sensors
  commonly store pixels in landscape with an EXIF `Orientation` tag saying
  how to rotate for display (e.g. a phone held sideways for a portrait
  shot), and `_extract_exif` is called on the pre-transpose image since
  `exif_transpose` doesn't guarantee the other EXIF tags (DateTime/GPS)
  survive on the returned copy. Skipping the transpose was a real bug: both
  the indexed `width`/`height` and the generated thumbnail came out
  landscape for portrait photos, since the raw sensor pixel grid is
  landscape regardless of the orientation tag. Don't read `image.size` or
  thumbnail straight off the `Image.open()` result again without
  transposing first.

  EXIF date/GPS are read when the content changed *or* the row has no
  thumbnail (`needs_exif`) — a missing thumbnail on an unchanged file
  means it was never successfully decoded (e.g. a HEIC indexed before
  `pillow-heif` was added), so its EXIF was never read either. In that
  backfill case only values EXIF actually has are written; an existing
  `created_at`/coordinates are never reset. A row with no `created_at`
  (`needs_date`) gets its date looked up the same way, without touching
  anything else.

  Whenever GPS coordinates are (re)extracted (`needs_exif`, same
  condition as `latitude`/`longitude` themselves), `_sync_one_file` also
  reverse-geocodes them into `location_name` via `_describe_location` —
  but only *after* the `with fs.open(...)` block has closed, deliberately:
  that's a network call to a third-party service (`geocode.py`), not file
  I/O, and shouldn't hold a backend file handle/connection (e.g. an SMB
  session) open while it runs.

  The reconciliation runs in its **own thread with its own `asyncio.run()`
  event loop** (`sync.start_sync()`), not as a bare `asyncio.create_task()`
  on the API's request-handling loop — the latter only makes progress while
  that loop happens to be ticking, which isn't guaranteed in general (e.g.
  it stalls indefinitely under FastAPI's `TestClient` between requests,
  which is how this was caught). Within that thread, files are fanned out
  across a `ThreadPoolExecutor` via `asyncio.gather`/`run_in_executor` so
  slow, network-bound backends (S3/SMB/NFS) aren't processed one file at a
  time.

  Progress (`processed`/`total`/`inserted`/`updated`/`deleted`/`status`) is
  a thread-safe module-level singleton (`sync.progress`, lock-protected).
  **`start_sync()` must flip status to `"running"` synchronously, inside
  `progress.try_start()`, before returning** — this isn't just tidiness: an
  earlier version only set `"running"` from inside the background thread,
  so a caller (test or real frontend) that called `POST /api/sync` and
  immediately polled `GET /api/sync/status` could read the *previous* run's
  stale terminal status, believe the new sync was already done, and move on
  while the real one kept running unobserved — corrupting whatever state it
  touched next (a later test's "idle" assertion, or a second sync call
  treating an existing photo as new again). `try_start()`'s single locked
  check-and-transition fixes both that race and a second one it closes for
  free: two near-simultaneous `start_sync()` calls could otherwise both see
  "not running" and both spawn a thread, double-processing the same files.
  Don't reintroduce a window between "decide to start" and "mark as
  running". Tests must call `sync.progress.reset()` between cases (see
  `conftest.py`'s `client` fixture) since it isn't reset per-request; shared
  test helpers (`write_image`, `sync_and_wait`) also live in `conftest.py`
  and are imported with `from conftest import ...` in test files.

  A per-file failure (corrupt/unreadable image) is caught in
  `_sync_one_file` and logged at `WARNING` with the offending relative path
  and a traceback (`exc_info=True`) — the file still gets indexed with
  metadata only (no width/height/thumbnail), it just doesn't fail the whole
  sync. A failure in `_run_sync` itself (backend unreachable, etc.) is
  caught at the top level, logged at `ERROR` via `logger.exception` (full
  traceback), and surfaces as `status: "error"` with the message in
  `GET /api/sync/status`'s `error` field. Both of these were previously
  silent (bare `except: pass` / `progress.fail()` with no log call) —
  don't reintroduce a silent except around backend I/O in this module.

  Anything else `_sync_one_file` raises for one file (its `fs.info`, the
  database write) is caught in `_run_sync`'s `handle`, logged at
  `WARNING`, and counted in the status's `failed` field — that file is
  skipped, the run continues. `handle` adds the path to `seen` *before*
  processing, which is what keeps a skipped file's existing row from
  being deleted as "missing"; keep that ordering. Backend calls in
  `_sync_one_file` (and `storage.read_original_bytes`) go through
  `storage.retry_transient`, which retries with backoff on SMB's "0
  credits are available" error: every thread shares one SMB connection,
  and `smbprotocol` raises instead of waiting when concurrent requests
  have used up the server-granted credit pool.

Moving metadata to Postgres means multiple API replicas *could* share that
part of the storage layer, but on-disk originals/thumbnails were never the
only obstacle: `sync.py`'s in-memory progress state and background thread
are per-process and aren't shared across replicas either, so
`api.replicaCount > 1` still isn't supported (see Helm values' note) —
don't add code that assumes otherwise without also addressing that.
Florence-2's loaded model (`chat.py`'s
module-level `_florence_model`/`_florence_processor`, lazily populated and
cached) is also per-pod, in-memory state — same caveat.

- `geocode.py` reverse-geocodes a photo's EXIF GPS coordinates into
  `photos.location_name`, a short human-readable place description (e.g.
  "Boone, North Carolina", "Grandfather Mountain State Park, Blowing
  Rock, North Carolina", or "Target, 123 North Point Pkwy, Alpharetta,
  Georgia" — see `_describe`'s own docstring for the street slot's
  placement) stored alongside the raw `latitude`/`longitude` —
  called from `sync.py`'s `_describe_location`, only when those
  coordinates are themselves (re)extracted (i.e. `content_changed`, same
  as `latitude`/`longitude` — no *automatic* backfill for this field
  during a sync, deliberately, same reasoning those two already have; see
  `start_refresh()` below for the manually-triggered one). Uses OpenStreetMap's
  Nominatim reverse-geocoding API — free, no API key, the same OSM service
  `PhotoMap.jsx` already depends on for map tiles — rather than a
  commercial geocoder requiring an account/billing.
  `LUMINARY_GEOCODE_BASE_URL` can point this at a self-hosted Nominatim
  instance instead (`config.get_geocode_base_url`); the public instance's
  usage policy caps requests at **one per second**, enforced globally
  (not per-thread) by `geocode._rate_limit()` — since `sync.py` fans files
  out across `MAX_CONCURRENCY` worker threads, this rate limit, not the
  network call itself, becomes the long pole of a sync for a GPS-heavy
  library against the public instance. Nominatim's policy also requires a
  descriptive `User-Agent` (`LUMINARY_GEOCODE_USER_AGENT`,
  `config.get_geocode_user_agent`) identifying the calling application.
  Deliberately uses only `urllib` (stdlib) rather than adding a new HTTP
  client dependency for what's a small, optional, best-effort feature —
  `geocode.reverse_geocode` raises on any failure (network, timeout,
  malformed JSON, Nominatim's own `{"error": ...}` "nothing here"
  response), and it's `sync._describe_location`'s job to catch that and
  log it, never `sync`'s own failure. `LUMINARY_GEOCODE_ZOOM`
  (`config.get_geocode_zoom`, default `18`, the maximum) picks which OSM
  feature layer the lookup resolves to (low = broad administrative area,
  high = up to building/named-business-level) — like
  `LUMINARY_FACE_MATCH_THRESHOLD` elsewhere, this has no single
  verified-correct value across very different photo subjects; treat it
  as a starting point to tune against your own library's real photos
  (lower it if a mostly-outdoor/park library ends up with overly narrow
  results). `geocode._PLACE_KEYS` is the ordered set of Nominatim address
  keys checked for a "notable place" name to lead with — it includes
  `shop`/`mall`/`office` (alongside `national_park`/`tourism`/`amenity`/
  etc.) specifically so a named business mapped as its own point/building
  in OSM (e.g. a Target) can surface as the location name instead of just
  its containing street/neighborhood; whether that happens for a given
  photo depends on GPS precision plus OSM's crowd-sourced coverage at
  that spot, not just this zoom/key config.

  `geocode.start_refresh()` (`routers/locations.py`'s "Refresh Locations"
  button, `POST /api/locations/refresh`) is the bulk, manually-triggered
  counterpart to the per-photo call above: with `rescan` it re-geocodes every
  photo with `latitude`/`longitude` (otherwise only those with no location and
  not `geocode_done`) — the only way an already-indexed photo
  picks up a `LUMINARY_GEOCODE_ZOOM`/`_PLACE_KEYS` change (e.g. the
  shop/street-address additions above) without its underlying file
  changing. Same background-job shape as `sync.py`'s/`recognition.py`'s/
  `enrich.py`'s own `start_refresh()` (own thread + event loop, atomic
  `try_start()`, work fanned out across a thread pool) — copy that
  pattern, don't reinvent it. `_refresh_one` writes back whatever
  `reverse_geocode` returns unconditionally, *including* `None` on a
  resultless-but-successful lookup — matching `sync.py`'s own
  `_describe_location` exactly, so a refresh reproduces what a fresh sync
  of the same coordinates would have written; only an exception (network/
  timeout/malformed response) leaves `location_name` untouched. Still
  subject to the same one-request/second cap against the public Nominatim
  instance as a sync is, since both go through the same `_rate_limit()`.

  `reverse_geocode` returns a `geocode.Place` — a `str` subclass (the
  `location_name` text) carrying `.country`/`.state`/`.city`;
  `geocode.location_fields()` turns any result (None, plain str, Place)
  into the four `photos` columns `location_name`/`location_country`/
  `_state`/`_city`, which sync, content-change reset and Refresh Locations
  all write together. The web sidebar's "By Location" tree
  (`web/src/locations.js`, `LocationTree.jsx`) reads only the structured
  columns: country at the root, US skipped (state is the root), then
  state, then city; no country → "Location Unknown", always last. Photos
  geocoded before those columns existed need "Refresh Locations".

- `trip_detection.py` / `trips.py` (`routers/trips.py`) are trip detection —
  see the README's "Trips" and `docs/database-schema.md`. **Only photos with
  both `created_at` and GPS take part**; a photo missing either is never put
  in a trip automatically (a user can still add one by hand). Postgres only —
  never the photos backend. `trip_detection.py` is pure (no DB/clock/I/O; all
  the algorithm's tests are in `test_trip_detection.py` and need no fixtures):
  per-year home detection (`detect_homes`), away/home by distance
  (`home_for`), segmenting (`detect`), naming, cover and map stops
  (`build_stops`). `trips.py` loads input, reconciles, and runs the job.
  Time zones are deliberately not determined: EXIF times are the wall clock
  where the photo was taken, so days are read off the string
  (`parse_timestamp` drops the fake UTC tzinfo `sync.py` attaches), and every
  threshold but `MIN_HOURS` is in days. **Reconciliation rule**: detection may
  create trips and extend them with photos in no trip; it never moves a photo
  between trips, merges, splits, or recreates a dismissed one (a tombstone row
  with `status = 'dismissed'`); `auto` members it no longer supports are
  released, `manual` ones never are; an unedited auto trip under
  `MIN_PHOTOS` is deleted, an edited/manual one is kept. Homes a user entered
  or confirmed win outright over detection. A rebuild is one transaction under
  an advisory lock (`trips.LOCK_KEY`, which the phase-2 edit endpoints must
  also take), so a cancelled run writes nothing. It runs as the `TRIPS` job
  *and* inline via `rebuild_quietly()` at the end of `sync._run_sync` and of
  Refresh Locations — inline on purpose, while that job still holds the slot:
  starting it as a job after sync would make the chained face matching find
  the slot busy. Adding a table that references photos means adding its
  cleanup to `storage.delete_photo`/`purge_all` and `sync._delete_missing`.
  **Editing** (`trips.py`'s "edits" section, `routers/trips.py`,
  `routers/homes.py`): every edit runs in `_edit()` — one transaction under the
  same advisory lock — and marks the trip `edited`, which is what stops
  detection deleting it. Adding photos by hand *moves* them (PK on
  `trip_photos.photo_id`) and leaves an exclusion on the trip they left;
  removing records an exclusion; merge keeps the trip that started first
  (adopting the first manual name); split moves photos from a date on to a new
  trip; both recompute trip/outing via `_refresh_trip_rows(reclassify=...)`
  (an edited trip's kind is otherwise the user's). **Dismissing keeps the
  trip's `trip_photos`** and flips `status`, so restore is just flipping it
  back; `_reconcile` treats those photos as `blocked` (never reassigned) and
  skips any candidate touching them. Don't delete a dismissed trip's members:
  detection would then recreate the trip. `TripNotFound`/`TripInvalid` are
  mapped to 404/422 in `main.py`. **Homes**: entering one, or editing/
  confirming a detected one, pins it (`source='manual' OR confirmed`) and
  detection then uses only pinned homes (`_resolve_homes` also drops stale
  unconfirmed auto rows). Confirming or editing a detected home confirms *all*
  detected homes — a move gives several dated ones that only make sense
  together; creating a manual home does not (it replaces them). Every home
  change calls `rebuild_after_home_change()`, which returns false (surfaced as
  `rebuild_started`) when another job holds the slot.

- **Movies** (`video.py`, `sync.py`'s `_sync_one_video`, `docs/video-support.md`):
  videos are rows in `photos` with `media_kind = 'video'` (`'animated'` is an
  animated GIF/WebP/APNG that is still an `<img>`; `'image'` the default).
  `sync.select_media_paths` adds `sync.VIDEO_EXTENSIONS` to discovery
  (`LUMINARY_INDEX_VIDEOS=0` turns it off) and drops the `.mov` half of a Live
  Photo (same-stem image beside it; `LUMINARY_INDEX_LIVE_PHOTO_VIDEOS=1` keeps
  it). `video.py` wraps the `ffprobe`/`ffmpeg` binaries (poster frame,
  duration, rotation-corrected size, creation time, ISO 6709 GPS); they need a
  seekable local file, so `_local_video` reads a local backend in place and
  otherwise copies to a temp file (capped by `LUMINARY_VIDEO_MAX_PROBE_BYTES`,
  `TMPDIR` is `/data` in Helm) — still read-only against the backend. Like
  everything optional here, a missing `ffmpeg`, an oversized or corrupt file
  indexes the row with metadata only and never fails the sync, and the app
  imports fine without the binaries (`video.available()`). A video is never
  captioned or scanned for faces/pets: `_sync_one_video` writes
  `face_detection_done`/`pet_detection_done` TRUE, and `recognition._list_photos`
  and `pets._photos_to_scan` exclude `media_kind = 'video'` — add the same
  guard to any new job that reads originals as images. Its description is
  composed by `enrich.py` from filename + place only. **No transcoding**:
  `GET /photos/{id}/original` streams the file as-is and, for a video,
  honours `Range` (`storage.stream_original_range`/`parse_byte_range`; the size
  comes from the backend, not `size_bytes`) — browsers won't seek without it.
  `POST /photos/{id}/chat` on a video is `422`. Existing GIFs are marked
  animated by a startup backfill; WebP/APNG only when sync next reads them.

- `duplicates.py` (`routers/duplicates.py`) is the background job behind the
  Manage page's "Identify Duplicates" for the *similar* and *all* types: the
  hash comparison plus thumbnail verification (`storage.find_similar_photos`)
  takes minutes on a big library and used to time out as one HTTP request.
  `POST /api/duplicates/refresh?mode=similar|all` starts it (job slot, cancel,
  progress via `GET /api/jobs` — `processed` stays 0 until the hash-comparison
  phase ends), and the finished rows are held **in memory** (latest run only,
  lost on restart → `GET /api/duplicates/csv` is then `404`). *Exact* copies
  stay a synchronous `GET /api/photos/duplicates/csv?mode=exact` — a single
  indexed `GROUP BY`, fast enough. Read-only, Postgres only.

- `jobs.py` is the **single job slot** (per process) shared by the seven
  long-running background jobs (`sync.py`, `recognition.py`, `enrich.py`,
  `geocode.py`, `pets.py`, `trips.py`, `duplicates.py`). In the worker process
  it is the in-process guard under the Postgres lock; in the API only
  `duplicates.py` ever claims it.
  Each `start_*()` calls `jobs.try_claim(kind)` first, which raises
  `jobs.JobBusy` (→ `409` via `main.py`) if *any* job holds the slot, then
  runs through `jobs.run_in_thread`. Cancellation is cooperative:
  `POST /api/jobs/cancel` sets a flag, each job checks `jobs.cancelled()`
  per file/photo, stops picking up work, and ends with progress status
  `"cancelled"`; the slot stays held until then (the UI shows "Cancelling").
  Every progress object's `finish`/`fail`/`cancel` calls `jobs.release(kind)`
  *inside its own lock, in the same step as setting the terminal status* —
  keep it that way, or a caller that sees "completed" can race a still-held
  slot (or a new job's `try_start` can see a stale `running`). A cancelled
  sync skips `_delete_missing` (never delete rows after a partial scan); a
  cancelled full face refresh leaves un-reached photos' faces/tags alone
  and skips the description re-enrich for photos it had already wiped
  (the `descriptions` step fixes those).
  `GET /api/jobs` (`routers/jobs.py`) returns `{active, cancelling,
  duplicates}` — only the duplicate search, the one thing the web UI polls. New
  background jobs must claim the slot the same way; `conftest.py` calls
  `jobs.reset()`.

- `enrich.py` composes `photos.description` — the description actually
  shown in the UI — by having a general-purpose LLM (any
  OpenAI-*compatible* chat endpoint, the same `LUMINARY_OPENAI_*` config
  `chat.py`'s `"openai"` backend already uses) rewrite whichever facts are
  already on hand for a photo into one short, natural-language
  description: its Florence-2 caption (`vlm_description` — see below, this
  is the column that used to be called `description` and held that raw
  caption directly), the names of any individuals currently tagged in the
  photo, `location_name`, and the filename/path. `enrich_description`
  never looks at the image again — only at text already in the database —
  which is what makes it cheap enough to call synchronously, inline, from
  several different request/job code paths (same reasoning
  `POST /api/photos/{id}/chat` already makes its own openai call
  synchronously as part of handling a request).

  `enrich_description(photo_id)` is called everywhere the facts it
  composes from can change for a photo: `sync.py`'s
  `_run_florence_pipeline` right after a fresh `vlm_description`/face set
  is written (even before anyone is tagged — `individuals` is just empty
  at that point); `recognition.py`'s auto-tagging, once per *photo* (not
  once per face matched — `enrich_description` already reads every tagged
  individual for a photo in one query) after a "Refresh Faces" run
  auto-matches at least one of a photo's faces; and the worker's
  `descriptions` step. It skips the LLM when the facts hash is unchanged
  (`force=True` overrides). **`people.py` never calls it** (explicit requirement:
  no LLM/embedding work in the API for tagging): the daily worker run picks
  tag changes up. Best-effort throughout, same shape as `geocode.py`/
  `chat.py`'s own derived fields: a failure (missing config, network
  error, malformed response) is logged and leaves `description` as
  whatever it already was — not cleared to `NULL` — never raised to any
  of those callers. None of them treat this as something whose failure
  should fail the sync/refresh it's attached to.

  The split into `vlm_description` (Florence-2's raw caption, not shown in
  the UI) and `description` (this module's rewrite, what's actually
  displayed) is itself a schema change on an existing column — see
  `database.py`'s `init_db()` and `db/create_tables.sql`'s `DO $$ ... $$`
  block, which renames a pre-existing `description` column to
  `vlm_description` (preserving its data) before re-adding a fresh
  `description`, guarded so it only fires once per database (a database
  already past this point, or created fresh after it, is untouched).

- `chat.py` is the chat assistant, and — since there is no search box any
  more — the app's only search UI. Two routes in `routers/photos.py` share
  one helper, `_chat()`: `POST /api/photos/{photo_id}/chat`
  (`chat_about_photo`) reads the full original via
  `storage.read_original_bytes` (unlike `stream_original`, chat needs the
  whole image in memory, not a chunked HTTP response), and
  `POST /api/chat` (`chat_about_library`) is the same with no photo open.
  Both call `chat.ask_events(photo_bytes, content_type, message, history)`, the
  first two `None` when there's no photo — the message is then plain text
  with no image part. There is one chat model, an OpenAI-compatible
  endpoint; Florence-2 is no longer a selectable backend (the old
  `backend` request field and the UI checkbox that set it are gone) but
  one of the *tools* that chat model can call — see "Tools" below.
  `_chat()` must not have an `except ValueError` branch: an earlier
  version had one (mapped to `400`), which also silently caught
  `pydantic.ValidationError` bubbling up from inside the `openai` SDK
  (e.g. parsing a non-conforming response from a self-hosted
  OpenAI-compatible server — it **is** a `ValueError` subclass) and
  misreported a real backend failure as a malformed request. Let anything
  chat.ask() raises other than `ChatNotConfigured` fall through to the
  generic `except Exception` → `502` (full traceback goes to the log
  either way).

  Both sides' real dependencies (`openai`; `torch`/`transformers`/
  `timm`/`einops`) are imported **lazily inside the functions that use
  them**, not at module top — `chat.py` itself, and the rest of the app,
  must keep importing cleanly whether or not either is installed. Don't
  move those imports to module level. Missing openai config or deps
  surface as `chat.ChatNotConfigured`, mapped to a `503` with a message
  naming what's missing — never let either reach the client as a bare
  `ImportError`/`500`.

  **Tools.** The model decides when to call one and with what text; each
  has a handler in `_TOOL_HANDLERS` taking `(arguments, turn)` and
  returning the text the model reads as the tool's result (appended to the
  conversation as a `role: "tool"` message by `_run_tool_calls`). What a
  tool *found* for the user travels separately, on the per-turn `_Turn`
  object, and comes back as `ChatReply.boxes`/`.search_results`.
  `_run_tool_calls` is a generator: around each call it yields a
  `{"tool": {"index", "name", "arguments", "status"}}` event, `"running"`
  *before* the handler runs and `"done"` after (see "Events" below) —
  that is how the chat window shows a slow search while it's still going.
  Nothing runs unless it's iterated.

  - `search_photos_by_text` → `storage.search_photos_by_text` (`ILIKE`
    across `filename`, `description`, `vlm_description`, `location_name`,
    tagged individuals' names and tag names; its `path_only` argument
    narrows it to `filename`, i.e. the path, ordered by it — a flag rather
    than a second tool, to keep the tool list small),
    `search_photos_semantic` →
    `storage.search_photos` (embedding similarity over the per-sentence `photo_embeddings` table — a photo scores as its best-matching description sentence; the old sidebar
    search), with an optional `match_level` mapped to a threshold by
    `_MATCH_LEVELS` — default `loose`. For the text search every
    whitespace-separated word must match (each in any field), and `storage._like_patterns` escapes `%`/`_` so a filename
    like `IMG_1234` matches literally.
  - A semantic search whose query is just a tag's name (case and a plural
    "s" ignored) is rewritten to `search_photos_by_tag` before its event is
    sent (`chat._prefer_tag`).
  - **Reranking** (`rerank.py`): `storage.search_photos` is two-stage — the
    sentence-embedding search retrieves the top `LUMINARY_RERANK_CANDIDATES`
    above `RERANK_RETRIEVAL_FLOOR` (not the caller's threshold), then a
    cross-encoder (`LUMINARY_RERANKER_MODEL`) re-scores each against its whole
    `description`; `similarity` becomes that sigmoid score and the threshold is
    applied to it. Fail-soft: off (`""`), missing, unloadable (remembered in
    `_load_failed`) or erroring → embedding order and cosine threshold, as
    before. `conftest.py` disables it; tests opt in by faking `rerank._reranker`.
    `_MATCH_LEVELS` were picked for cosine — tune with `make eval-search`.
  - **The search list.** A search's matches never go into the model's
    context (a small-context self-hosted model can't carry hundreds of
    file names back and forth). They go into `_Turn.search_list` —
    `{"id", "filename", "score"}` entries, score 0–1, always kept best
    score first (`_by_score`, a stable sort) — and the model is told only
    the list's size, its highest/median/lowest score and the names of the
    best `_SEARCH_PREVIEW_COUNT` (`_search_list_text`). Only the semantic
    search grades its matches (cosine `similarity`); every other match
    scores `_EXACT_MATCH_SCORE`. Every search tool takes a `mode`: `new`
    (the default, replace the list), `filter` (keep only listed photos
    that also match — the storage functions' `photo_ids` argument applies
    the restriction in SQL, before the limit; a photo keeps the *lower* of
    its two scores) or `add` (union, the *higher* score). Two more tools
    work on the list alone: `search_list_stats` (the same figures, plus
    how many entries are at or above / below an optional `score`) and
    `truncate_search_list` (drop entries below `min_score`). Scores are
    percentages in everything the model reads or writes;
    `_score_argument` takes a value of 1 or less as a fraction. A search,
    filter or truncation that would leave nothing never empties a list
    that has photos in it — the list is left as it was and the model is
    told so (`_apply_search`).
    A condition that matched nothing as a `filter` is also refused as a
    `new` search for the rest of the turn (`_repeats_empty_filter`).
    There is no server-side conversation state, so the list survives
    between messages by round trip: `ChatReply.search_results` hands it to
    the web UI, which sends it back as `ChatRequest.search_list` with the
    next message. `search_results` is `None` unless a tool *set* the list
    this turn (`_Turn.set_search_list`) and `[]` when a first search found
    nothing; keep those distinct, the frontend only switches the gallery
    to "Search Results" for a non-`None` value. `search_list_stats` and a
    no-op truncation leave it `None`.
  - `search_photos_by_individual` / `search_photos_by_tag` →
    `storage.search_photos_by_individual` / `_by_tag`, which return
    `(names matched, photos)`. `storage._match_names` resolves the model's
    text to individuals/tags: an exact case-insensitive name if there is
    one, otherwise every name containing it. A name matching *nothing* is
    deliberately not recorded as a search (`search_results` stays `None`,
    the gallery doesn't flip to an empty result) — the model is told to
    call the list tool instead; a real individual tagged in no photos is a
    search, with `[]`.
    `search_photos_by_individual` also takes an individual *group* name
    (`storage._match_individuals`: exact individual, exact group, partial
    individual, partial group, in that order; a group means all members),
    and covers pets, since they are individuals too.
    Matching is exact-then-substring, so a nickname ("Danny" for "Daniel") matches
    nothing by itself; the tool's description tells the model to call `list_individuals`
    first or pass likely variants in the optional `names` array (alternative names for
    the **same** individual, unioned; two different people are still two searches with
    `mode: "filter"`). `evals/cases.json`'s `individual-nickname*` cases cover it.
    **Who is asking**: for an SSO user `routers/photos._chat` passes the principal's
    display name to `chat._with_user`, which prefixes the message ("I"/"me" = that
    name); password logins pass none, so "Admin"/"Guest" are never treated as people.
  - `search_photos_by_album` / `search_photos_by_trip` (same named-search
    shape). Album members come from `albums.member_ids`, computed per call
    like everywhere else; trips are `status = 'active'` only (dismissed ones
    are admin-only elsewhere).
  - `search_photos_by_details` → `storage.search_photos_by_details`:
    `media_kind`, `date_from`/`date_to` (`YYYY[-MM[-DD]]`, inclusive at their
    own precision, compared on `left(created_at, len(bound))`) and
    country/state/city (`ILIKE` on the structured location columns). One
    tool rather than these parameters on every search, to keep the tool
    list small for small-context models; narrowing another search is
    `mode: "filter"`.
  - `list_individuals` / `list_tags` / `list_albums` / `list_trips` →
    `storage.list_individual_names` (with `kind` person/pet and `group`) /
    `list_tag_names` / `list_album_names` / `list_trip_names` (with dates
    and trip/outing): every name with its photo count, as text for the
    model. Not searches — they never touch `search_results`, and unlike a
    photo search the *whole* list goes to the model, since its answer is
    the only place the user sees it.
  - `locate_object` → `chat.locate_object(photo_bytes, phrase)`:
    Florence-2 phrase grounding on the *original* bytes, not the
    downscaled copy the chat model was sent — boxes must be in the
    original photo's pixel space. Only offered while a photo is open and
    `_object_search_available()` finds torch/transformers via
    `importlib.util.find_spec` (a lookup, not an import).

  `_ask_openai_events` loops up to `_MAX_CHAT_ROUNDS` times; `_chat_tools()`
  omits `tools` on the last round so a turn always ends in an answer, and
  omits the key entirely (never an empty list) when no tool is offered.
  Before that last round `_LAST_ROUND_NOTE` is added to the newest tool
  result, and a call the model still writes out as text (`<tool_call>…`) is
  cut from the reply, streamed or not (`_LEAKED_CALL`, `_OUT_OF_STEPS`).
  `LUMINARY_CHAT_TOOLS` (`config.get_chat_tools()`, default on) switches
  all of them off: an OpenAI-compatible server without tool calling
  enabled (e.g. vLLM without `--enable-auto-tool-choice`) rejects any
  request carrying `tools`, which would otherwise break chat outright —
  with it off there is no search at all. A tool failure — Florence-2 or
  the embedding model missing, a crash, malformed arguments, an unknown
  tool name — is never raised: it's logged and handed back to the model as
  the tool's result text, so the model can still answer.

  The tool descriptions are the only place the model is told what the app
  is and that search results are displayed to the user — there is
  deliberately no system message, since some self-hosted chat templates
  reject the system role.

  **Slow tools** (`chat._SLOW_TOOLS`: `search_photos_semantic`, `locate_object`).
  With `ChatRequest.confirm_slow_tools` (web and iOS set it; off otherwise, so
  older clients still work) the turn ends in a `{"confirm": {name, arguments,
  state}}` event instead of running one; the client sends the same request again
  with `resume: {approved, state}`. `state` is the paused turn's tool messages and
  pending calls (client input like `history`; roles are re-checked). While one
  runs (on its own thread) it emits `{"progress": {index, label, done, total}}`,
  and the semantic search, which reranks `storage.RERANK_BATCH` photos at a time,
  also early `search_results`. **Stop is the client dropping the request**: the
  route sets `cancel` when the response ends, and tools check `turn.cancel`
  between batches (Florence through a stopping criterion). No job state is held
  in the API. nginx has its own chat location (long read timeout, no buffering).

  **Keepalive.** `routers/photos._with_keepalive` sends a blank line every
  `_KEEPALIVE_SECONDS` while waiting for the next event, so a slow tool
  doesn't leave the response silent long enough for the Route (30s) or
  nginx to drop it.

  **Events.** A chat response is always a stream. `_chat()` calls
  `chat.ask_events(...)` and returns its events as a
  `StreamingResponse(..., media_type="application/x-ndjson")`, one JSON
  line each — there is no JSON `ChatResponse` any more (it existed only
  for the non-streamed reply, which had nowhere to report a tool call
  before the whole turn was over). An event is a dict with one key:
  `{"tool": {...}}` (above), `{"text": ...}` for a piece of the reply,
  `{"boxes": [...]}` after an object search found something, or
  `{"search_results": [...]}` after the search list changed.
  `LUMINARY_OPENAI_STREAMING` (off by default,
  `config.get_openai_streaming()`, `chat.should_stream()`) now only
  decides how the reply *text* arrives: on, the model is called with
  `stream=True` and each delta is a `text` event; off, the reply is one
  `text` event at the end (and text a model writes alongside a tool call
  isn't shown). `chat.ask()` (the whole reply as a `ChatReply`) and
  `chat.ask_stream()` (always `stream=True`) are the same loop,
  `_ask_openai_events(..., stream)`, consumed differently — keep it one
  loop. A streamed tool call arrives in fragments across chunks (id/name
  once, the arguments JSON in pieces, keyed by `index`); `_streamed_round`
  reassembles them and *returns* `(text, calls, usage)` to the loop, the
  same triple `_plain_round` returns.

  Errors: `_ask_openai_events` runs `_prepare_openai_call()` (config
  validation + building the `openai` client/messages) **eagerly, before
  the generator is returned** — not inside the generator function — so
  `ChatNotConfigured` raises synchronously from `chat.ask_events(...)`.
  `_chat()` then also reads the *first* event before constructing the
  `StreamingResponse`, which runs the first call to the model: a wrong
  model name or an unreachable endpoint is therefore still a normal
  `503`/`502` `HTTPException`. Don't collapse `_ask_openai_events` into a
  single generator function, and don't drop that first `next()` — once the
  HTTP response has started, the status code can no longer change, so a
  failure after that point is the one case handled by yielding an inline
  `{"text": "\n[chat backend failed]"}` event into the stream instead,
  logged server-side either way.

  **The chat model** (`_ask_openai_events`): `LUMINARY_OPENAI_BASE_URL` has
  no default of our own choosing — leaving it unset falls through to the
  `openai` SDK's own default (`api.openai.com`), which is only correct if
  that's genuinely the target; don't special-case or assume it elsewhere.
  `LUMINARY_OPENAI_MODEL` likewise has no default — a self-hosted server's
  model name is arbitrary, there's nothing sensible to guess. The image is
  base64 data-URL-encoded and attached to the *current* message on every
  call (not just the first turn), so it works the same regardless of
  whether a given OpenAI-compatible server retains image content referenced
  from earlier turns in the conversation. Before encoding,
  `_downscale_for_chat` caps the image's longest side at
  `_MAX_CHAT_IMAGE_DIMENSION` (2048px) — originals indexed from a modern
  phone are commonly 10+ megapixels, and sending one at full resolution to
  a self-hosted multimodal gateway (vLLM and similar) is a real way to get
  an opaque `500` back, since many such servers have a much smaller max
  input resolution than that. Best-effort: if the bytes don't decode as an
  image for any reason, it falls back to the original bytes unchanged
  rather than failing the chat request over this. `_ask_openai_events`'s
  `generate()` also wraps the `client.chat.completions.create`
  calls to log the raw upstream response body
  (`_log_upstream_error_body`) on failure — the `openai` SDK's own
  exception message is sometimes just a bare status code with no detail
  when a self-hosted gateway's error body doesn't match the shape it
  expects, and that body is usually where the actual diagnostic is.

  **Florence-2** (`locate_object` / `caption_image` / `_load_florence`):
  loads `LUMINARY_FLORENCE_MODEL` (default `microsoft/Florence-2-base`) via
  `transformers.AutoModelForCausalLM`/`AutoProcessor` with
  `trust_remote_code=True`, per the
  [model card](https://huggingface.co/microsoft/Florence-2-base)'s sample
  code — lazily, on first use, under a lock, then cached in the module
  globals for the life of the process. **This is not a conversational VQA
  model**: its public API is a fixed set of task-prompt tokens (captioning,
  OCR, object detection, phrase grounding) with no token for open-ended
  question answering — which is why it's a tool of the chat model, not a
  chat backend. Exactly one task takes free text alongside the task
  token — `<CAPTION_TO_PHRASE_GROUNDING>` (`chat._FLORENCE_GROUNDING_TASK`)
  — and it means "locate this phrase in the image", returning bounding
  box(es), not an answer. `locate_object` uses that task with the tool's
  `object` argument as the phrase (formatted into text for the chat model
  by `_format_grounding_result`); `<MORE_DETAILED_CAPTION>`
  (`chat._FLORENCE_CAPTION_TASK`) is `caption_image()`, used only by
  `sync.py`. Don't route text into any *other* task token without
  re-reading the model card first — none of the rest take a text input, and
  the model wasn't trained to combine them with trailing free text the way
  `run_example()` does for grounding specifically (task token and text
  concatenated with no separator — match that exactly, it's part of the
  trained format, not just a readability choice). `_run_florence_task` must
  not `import torch` before calling `_load_florence()` — that import has
  to happen after `_load_florence()` has already succeeded (confirming
  torch is actually importable), or a missing-dependency environment
  raises a raw `ImportError` instead of the intended `ChatNotConfigured`.

  **Pin `transformers==4.49.0` exactly** — don't bump it without testing
  Florence-2 loads afterward. Its model repo ships its own modeling/config
  code via `trust_remote_code=True`, written against an older transformers
  API; newer releases (confirmed as of `5.21.0`) stopped unconditionally
  setting generation defaults like `forced_bos_token_id` on
  `PretrainedConfig`, which that custom code reads directly and crashes on
  with `AttributeError: 'Florence2LanguageConfig' object has no attribute
  'forced_bos_token_id'` — a load-time failure, not a chat-time one, so it
  doesn't surface as `ChatNotConfigured`. `4.49.0` is confirmed working
  (loaded and generated successfully end-to-end against real
  `microsoft/Florence-2-base` weights on CPU) — see the
  [Florence-2-large-ft discussion board](https://huggingface.co/microsoft/Florence-2-large-ft/discussions/40)
  for multiple independent reports of the same fix.

- `tracing.py` is MLflow tracing of the LLM work: one trace per chat turn
  (`chat.py`: an `AGENT` root span, a `CHAT_MODEL` child per model round, a
  `TOOL` child per tool call) and one per description rewrite
  (`enrich.py`'s `_compose`). Off unless `MLFLOW_TRACKING_URI` is set
  (mlflow's own variable, like `MLFLOW_TRACKING_AUTH`/`_WORKSPACE`/
  `_TOKEN`, which mlflow reads itself; `MLFLOW_EXPERIMENT_NAME` defaults
  to `luminary`). **Tracing must never fail or slow what it traces**, and
  everything odd about the module follows from that:
  `configure_tracing()` (called from `main.py`'s lifespan) only starts a
  daemon thread; `_connect()` on that thread does the lazy `import mlflow`
  (seconds, and the app must run without the package) and
  `mlflow.set_experiment()`, the call that raises when the server can't be
  reached. A failure is logged at `ERROR` and retried with backoff (30s
  doubling to 10min); until one attempt succeeds `tracing._mlflow` is
  `None` and `start_trace()` returns a `Span` that does nothing. That
  gate matters for more than the exception: against an unreachable server
  mlflow's own span start swallows the error but blocks the traced
  request on HTTP retries first. After connecting, every mlflow call goes
  through `Span._safely`/`_start`'s `try/except` (logged, dropped); spans
  are exported from mlflow's background queue, so a server that dies
  later costs log lines only (verified against a real `mlflow server`
  killed mid-run). Spans take an **explicit parent** (`Span.child` →
  `mlflow.start_span_no_context(parent_span=...)`); don't switch to
  `mlflow.start_span`/`@mlflow.trace`/`mlflow.openai.autolog()`. Those
  find their parent through a context variable, and a chat turn is a
  generator that `StreamingResponse` advances from a different worker
  thread on each step, so the context set on one step isn't there on the
  next (an autologged call would start a trace of its own). Doing the
  model spans by hand is also what lets `chat._messages_for_trace` swap
  the open photo's base64 data URL for a size note. The chat root span is
  ended in a `finally`, so a turn the client abandoned (`GeneratorExit`)
  is still recorded. `conftest.py`'s `client` fixture unsets
  `MLFLOW_TRACKING_URI` so a test run never traces to a real server.

- `people.py` (`routers/individuals.py`, `routers/faces.py`) is manual face
  tagging — a catalog of named individuals (`individuals` table) and a
  `person_id` column on `faces`, both distinct from `sync.py`'s Florence-2
  face *detection*: this module never detects anything, it only records a
  user's manual assignment of an already-detected face to a person. See
  `docs/database-schema.md`'s `individuals` section for the full schema.
  `people.tag_face` reads face+photo metadata in one connection, reads the
  original off the photos backend with *no* connection held (mirrors
  `storage.py`'s per-operation-connection pattern, just split around
  potentially-slow backend I/O rather than holding a connection through
  it), then writes the update in a second connection. Tagging also crops
  the face rectangle out of the original (same EXIF-transposed pixel space
  `sync.py`'s detection used) and stores it as that individual's
  `representative_thumbnail` — the most recently tagged face wins, there's
  no gallery of every face ever tagged to a person. Re-tagging a face to a
  different person just overwrites `person_id` and the representative
  crop; there's no untag endpoint yet. Note `storage.replace_faces` (full
  rewrite on re-sync, new `id`s every time) means a photo whose content
  changes loses its face tags along with its stale boxes — tagging doesn't
  try to survive that.

  (As of `recognition.py` below, `people.tag_face` also always sets
  `faces.tag_source = 'manual'`, and the old "there's no untag endpoint"
  note above is stale — see `DELETE /api/faces/{id}/tag`/`untag_face` and
  `DELETE /api/individuals/{id}`/`delete_individual`, both of which clear
  `person_id`/`thumbnail`/`tag_source`/`match_confidence` together.)

  `individuals.representative_thumbnail` is a *copy* of a face crop: anything
  that removes or moves a face must call
  `database.repair_representative_thumbnails` in the same transaction (the
  worker's `backfill` and `faces` steps run it for everyone).

  (`people.py` never rewrites `photos.description`: `tag_face` leaves it,
  while `untag_face`, `delete_individual` and a re-tag to someone else set it
  to `NULL` and delete its description `photo_embeddings` rows in the same
  transaction. The worker's `descriptions` step regenerates it.)

- **Confirming auto tags** (`people.confirm_faces`, `POST /api/faces/confirm`
  `{person_id, face_ids}`, `EDITOR_UP`, `web/src/components/FaceReview.jsx`): sets
  `tag_source = 'manual'` and clears `match_confidence`; a confirmed tag *is* a
  manual tag everywhere, matching references included. **It never writes to a
  manual face** (explicit requirement), whoever it names: `tag_source = 'auto' AND
  person_id = ...` is part of the `UPDATE` itself -- don't turn it into a
  check-then-write. Skipped ids (manual, stale, unknown) aren't errors; the
  response lists the ids confirmed. Only those faces' overlapping rejections for
  that person are deleted. No model work, original read or description change.
  More generally, no run or bulk action may change who a face is tagged as unless
  the user chose those faces. There is no un-confirm. The Faces page splits each
  list into "To review" (auto) and "Confirmed" (collapsible, "Confirmed" collapsed by
  default), both newest photo first (the server's order; "To review" has a sort menu: date
  either way, or confidence highest first), with a ✓ per
  tile, selection (checkbox, Cmd/Ctrl-click, Shift-click) with bulk confirm, and
  drag onto "Confirmed". The Manage page and iOS have none of this.

- **Individual groups** (`people.py`'s "Groups" section, `routers/individuals.py`'s
  `/individual-groups`, `web/src/individuals.js`): optional. `individual_groups`
  (`id`, unique `name`, nullable `sort_order`) plus `individuals.group_id`/
  `sort_order`, all nullable; no FK, `delete_group` ungroups members (never
  deletes them). Ordering everywhere (SQL and `compareByOrder`): numbered
  first ascending, then the rest alphabetically. PATCH bodies are partial
  (`model_fields_set`); explicit `null` clears. The sidebar's "By Individual"
  shows non-empty groups (group order) then ungrouped individuals; groups are
  managed on the Manage page.

- `pet_detection.py` finds cats and dogs (torchvision's COCO Faster R-CNN
  MobileNetV3, no new dependency; weights cached by `download_models.py`) and
  returns the same box dicts as `face_detection.detect_faces` plus
  `kind: "pet"` / `species`. The box is the **whole animal**, not its face
  (pets are photographed side-on and from behind). It is stored in the
  `faces` table with `faces.kind = 'pet'`; `individuals.kind` is `person` or
  `pet`, and `people.tag_face` raises `KindMismatch` (→ `409`) when they
  differ. `sync._detect_pets` is best-effort and **must never cost a photo
  its human faces**: it returns `None` ("didn't run": disabled via
  `LUMINARY_PET_DETECTION=0`, torch/torchvision/weights missing, or an
  error), which leaves `photos.pet_detection_done` FALSE so a later backfill
  can find the photo, while the human faces/caption are stored regardless.
  `storage.replace_faces(photo_id, boxes, kinds=None)` is **kind-scoped**:
  `kinds=["person"]` / `["pet"]` replace only those rows (tags included) and
  leave the rest alone; `kinds=None` still wipes everything (sync's
  content-change path). `recognition.py` matches **each kind with its own embedder and
  thresholds**, never across kinds: `_run_refresh` builds a plan per kind
  (`KINDS`; `_reference_embeddings`/`_candidate_faces`/`_rejection_embeddings`
  all take a `kind`, rejections via a join to `individuals.kind` since
  `face_rejections` has no kind column) and `_match_kind` runs the pass.
  Humans use InceptionResnetV1; pets use DINOv2 (`pet_embedding.py`, via
  `transformers` — no new package; CLS + mean patch tokens, L2-normalized,
  crop squashed to 224x224, not centre-cropped). `_embed_for(kind, image)`
  is the dispatch; `_embed` itself stays the face embedder so existing
  fakes of it keep working. Keep the two vector spaces apart: a pet crop
  embedded by the face model (or vice versa) would silently match the wrong
  references. Thresholds are separate settings
  (`LUMINARY_PET_MATCH_THRESHOLD` default 0.8, `LUMINARY_PET_REJECT_THRESHOLD`
  0.92) on a **different scale**: DINOv2 cosines run high (two unrelated
  synthetic images already scored 0.79), so the defaults start strict —
  too loose writes wrong tags, too strict only matches nothing, and the
  closest-unmatched log line names the variable to tune. Neither default is
  validated on real pet photos. A missing/unloadable pet model
  (`PetRecognitionNotConfigured`) skips pets for that run and never fails
  the human matching. The full-refresh redetect passes `kinds=["person"]`
  so it never wipes pet boxes or tags; `people.untag_face` records the
  threshold of the face's own kind on a rejection. A photo with both a
  human and a pet candidate is read once per pass. Existing libraries aren't
  re-scanned by sync (their `face_detection_done` is already TRUE), so
  `pets.py` is the **non-destructive backfill** (`POST /api/pets/refresh`,
  the Manage page's "Scan for Pets" (its "Rescan photos already scanned" checkbox passes `rescan`)): it visits only photos with `NOT
  pet_detection_done`, calls `replace_faces(..., kinds=["pet"])` and sets the
  flag, so it never touches human faces or tags, is idempotent (a second run
  finds nothing), and leaves a photo owed (retried next run) if its original
  can't be read/decoded or detection errors. Like Full Face Refresh it checks
  `pet_detection.ensure_configured()` (and `LUMINARY_PET_DETECTION`) *before*
  any photo and fails the run up front. `enrich.py` lists tagged pets separately ("Pets
  identified ... (animals, not people)") so the description never calls a
  dog a person. `conftest.py` sets `LUMINARY_PET_DETECTION=0`; tests opt in
  and fake `pet_detection.detect_pets`.

- `recognition.py` (`routers/faces.py`'s `POST /api/faces/refresh`,
  `GET /api/faces/refresh/status`) is *automatic* face tagging — "Refresh
  Faces" matches every still-untagged detected face against individuals a
  user has already manually tagged at least one face for, auto-assigning
  `faces.person_id` wherever the match is confident enough. It never
  detects faces itself (that's still `sync.py`/Florence-2); it only decides
  *whose* face an already-detected box is. See `docs/database-schema.md`'s
  "Automatic face recognition" section for the full schema/design writeup
  (the `faces.tag_source`/`match_confidence` columns, the match threshold,
  etc.) — the two invariants worth repeating here since they're easy to
  accidentally break when touching this code: auto-tagging only ever
  writes to faces where `person_id IS NULL` (never an existing tag;
  `face_recheck.py` only reports), and reference embeddings
  (`_reference_embeddings()`) are built *only* from `tag_source = 'manual'`
  faces, never from previously auto-matched ones — an incorrect auto-match
  must never become a future reference that reinforces itself. Whenever
  `_process_photo_faces` auto-tags at least one face in a photo, it also
  calls `enrich.enrich_description(photo_id)` once for that photo (not
  once per face) — see
  `enrich.py`'s entry above.

  `start_refresh(full: bool = False)` has two callers with two very
  differently-scoped behaviors, not one. `sync.py`'s post-sync trigger
  passes the default, `full=False` — incremental, candidates are only
  still-untagged faces, existing faces/tags left completely alone (cheap/
  idempotent after the first pass, run after every sync with no extra
  cost for a library that hasn't changed).

  `routers/faces.py`'s "Full Face Refresh" **button** (Manage page's danger
  zone; the former non-destructive "Refresh Faces" button was removed as
  redundant with the sync-triggered match) passes `full=True`, a deliberately destructive operation: the premise (per
  whoever clicks it) is that `LUMINARY_FACE_DETECTION_THRESHOLD`/
  `LUMINARY_FACE_MIN_SIZE` (`face_detection.py`, above) just changed, so
  every existing face *box* — not just its tag — was detected under
  settings that no longer apply. Before matching starts,
  `_redetect_photo_faces` re-runs `face_detection.detect_faces` for every
  already-indexed photo against the *current* settings and replaces that
  photo's faces (`storage.replace_faces`, deletes-then-reinserts with
  fresh ids — the same "re-detection also wipes tags" behavior `sync.py`'s
  own content-change path already has, just triggered by a settings
  change instead of a file change). `detect_faces` returns, and
  `replace_faces` stores, each box's own `detection_confidence` (MTCNN's
  per-candidate probability, the same score `LUMINARY_FACE_DETECTION_
  THRESHOLD` is compared against — a new `faces` column, `NULL` for any
  row detected before it existed, same as the other `ALTER TABLE ADD
  COLUMN`-never-backfills gaps elsewhere in this file) — unrelated to
  `match_confidence` below, which is a different, later score for a
  different question (*whose* face, not *whether* it's a face).
  `PhotoModal.jsx`'s "f" overlay (below) shows this per box regardless of
  tag state. That means a full refresh discards
  *every* tag in the library, manual or auto, along with the stale boxes
  — a box detected under the old sensitivity may not be the same face (or
  exist at all) under the new one, so a tag pointing at it is exactly as
  stale. `face_detection.ensure_configured()` is checked once, up front,
  *before* any photo is touched — a missing torch/facenet-pytorch
  dependency must fail the whole run before anything is wiped, not get
  discovered photo-by-photo after some faces are already gone with
  nothing to replace them. This is a confirmed, deliberate trade-off
  (confirmed with the person who requested it, given how destructive it
  is): after a full refresh, every individual needs at least one face
  manually re-tagged again before `_reference_embeddings` has anything to
  match future candidates against — `total`/`matched` will legitimately
  show candidates-but-zero-matches until that happens, not a bug.
  `_redetect_photo_faces` only skips `storage.replace_faces` entirely
  (leaving a photo's existing faces completely alone) when its original
  can't be read/decoded this time — "detection didn't run" must not look
  like "detection ran and found zero faces". Every photo that had *any*
  tagged face before the redetect (`_photos_with_tagged_faces`, read
  before any replace_faces call) gets `enrich.enrich_description` called
  afterward, same reasoning as `people.delete_individual`'s own bulk-clear/
  enrich pattern — "who's in this photo" just changed there too,
  independent of whatever the subsequent re-match does or doesn't find.

  Uses facenet-pytorch's `InceptionResnetV1(pretrained="vggface2")` for
  embeddings, deliberately not DeepFace (which would need TensorFlow, a
  *second* multi-GB ML framework, alongside the torch/transformers stack
  Florence-2 above already requires) — see `requirements.txt`'s comment.
  Matching itself only ever uses that embedding half against boxes that
  already exist, from `face_detection.py`'s MTCNN (see that module's own
  entry above for why detection moved off Florence-2's `<OD>` task) —
  this module doesn't call `detect_faces` itself for the *matching* step.
  The one exception is the `full=True` redetect step above, which does
  call `face_detection.detect_faces` directly, through the same MTCNN
  `face_detection.py` already loads for `sync.py`'s own indexing.
  `_embed()`
  calls `_load_embedder()` first (raises `FaceRecognitionNotConfigured`,
  mirroring `chat.ChatNotConfigured`, if torch/facenet-pytorch aren't
  installed) before its own bare `import torch`/`torchvision`/
  `facenet_pytorch` imports — same ordering as `chat.py`'s
  `_run_florence_task` relative to `_load_florence()`. The background job
  itself (`_RefreshProgress`/`progress`/`start_refresh()`) mirrors
  `sync.py`'s `_SyncProgress`/`progress`/`start_sync()` almost verbatim
  (same atomic `try_start()` locking, same "runs in its own thread with its
  own event loop" reasoning, same "errors surface via polling status, the
  POST itself never fails synchronously" shape) — don't reinvent that
  pattern if you add a third background job, copy this one (or sync.py's).
  One deliberate difference: `_RefreshProgress.record(count)` takes a
  count, not always 1 — a whole photo's candidate faces are processed (and
  its original read) together as one executor unit, not one face at a
  time, so progress advances in per-photo batches.

  **Rejections.** `people.untag_face` on an `'auto'` face (never a manual
  one), or `tag_face` changing it to someone else, inserts a `face_rejections` row (crop, `match_confidence`,
  threshold in force) before clearing the tag. `_rejection_embeddings()`
  embeds those crops each run and `_process_photo_faces` walks individuals
  best-score-first, skipping one (and logging it, and stamping the row's
  `last_vetoed_*`) when `_veto_reason` finds the same box, a near-duplicate
  (`LUMINARY_FACE_REJECT_THRESHOLD`), or a rejection at least as similar as
  the reference; the runner-up can still win. Rejections survive re-detection
  (unlike tags) and are removed by manual re-tag, `delete_individual`,
  `delete_photo`/`purge_all` and `sync._delete_missing`. The Manage page
  shows them per individual in a collapsed "Unmatched auto-tags" `<details>`
  under the faces grid (`routers/individuals.py`'s `/rejections`,
  `routers/rejections.py`); its "Allow matching again" button just deletes
  the row. See `docs/database-schema.md`.

  `LUMINARY_FACE_MATCH_THRESHOLD` (`config.get_face_match_threshold()`,
  default `0.4`) has no verified-correct value — confirmed empirically
  that `InceptionResnetV1`'s output is L2-normalized (`.norm()` ≈ 1.0, so
  cosine similarity is at least a valid metric for it), but there's no
  published "same person" cosine cutoff for this exact model/weights the
  way there is an L2-distance threshold for the original FaceNet paper's
  own embeddings. An earlier default of `0.6` was confirmed too strict in
  practice — real same-person matches scored below it and were silently
  skipped, so a whole run completed having matched nothing. Don't just
  pick another number if this comes up again: `_run_refresh` logs the
  single closest unmatched candidate's actual score at `INFO` whenever a
  run matches 0 faces (`LUMINARY_LOG_LEVEL=DEBUG` logs every candidate's
  score, inside `_process_photo_faces`) specifically so the real number
  from the user's own library drives the threshold, not another guess.
  Both log lines resolve `_individual_names()` and the photo's `filename`
  rather than logging bare `face_id`/`person_id` UUIDs -- there has to be
  something an operator can actually go look at to answer "is this really
  the same person" (the real original ask that exposed the `tag_source`/
  `thumbnail` backfill bugs above in the first place).

  If real same-person pairs keep scoring low even after raising/lowering
  the threshold, suspect the crop before the number: candidates are
  Florence-2's generic object-detection box, with no face-*alignment* step
  (no eye/landmark-based rotation/scaling) before embedding --
  deliberately not using facenet-pytorch's own `MTCNN`, which normally
  provides that alignment as part of detecting+cropping (see this
  module's own docstring on why we skip it). A loose/off-center box can
  suppress genuine similarity scores across the board, not just for one
  photo.

  **Embedding cache.** `faces.embedding`/`embedding_model` hold each candidate's
  embedding (float32 bytes) once computed, so a later refresh compares vectors
  instead of re-reading the original and re-running the model for every
  still-unmatched face; the original is read lazily, only for an uncached face or
  to crop the thumbnail of a face that matches. `_embedder_id(kind)` is stored
  with it and a mismatch recomputes. Re-detection gives new face ids, so stale
  embeddings go with the old rows. References and rejections are still embedded
  each run. Scoring is numpy (`_reference_matrix`/`_rank_references`).
  `POST /faces/{id}/tag` does only the DB write inline; the crop runs as
  a background task (`people.finish_tag`).

  `_backfill_missing_reference_thumbnails()` (called at the top of
  `_run_refresh`, before `_reference_embeddings()`) exists because of a
  second instance of the exact "`ALTER TABLE ADD COLUMN` never backfills
  existing rows" bug `database.init_db()`'s `tag_source` backfill fixes —
  but one column earlier (`faces.thumbnail`) and one migration earlier, so
  a face manually tagged before *that* column existed has `person_id` set
  but `thumbnail` still `NULL`. This one can't be a bare SQL `UPDATE` like
  the `tag_source` fix (there's nothing to copy it from — it has to be
  re-cropped from the photo's original bytes, real I/O), so it can't live
  in `init_db()` without that module importing `storage`/`people` and
  creating a circular import; it runs lazily instead, once per refresh,
  right before the thumbnails it backfills get read. Without it, such a
  face is invisible to `_reference_embeddings()`'s `thumbnail IS NOT NULL`
  filter, so that individual has *no* reference embedding and can never
  be auto-matched against regardless of the threshold — if a "Refresh
  Faces" run reports "no individuals have a manually tagged face yet"
  despite faces clearly being tagged, check for *this* gap (missing
  thumbnails) before suspecting `tag_source` again.

## Web architecture (`web/src/`)

- **The photo list is kept small** (slow connections): `GET /api/photos` returns
  `PhotoSummary` (no `description`/`vlm_description`, via `storage.LIST_COLUMNS`)
  with an `ETag`, so an unchanged library is a `304`. Descriptions come from
  `GET /api/photos/{id}` when shown: `descriptions.js`'s `useDescription` (tile
  hover, viewer) and `PhotoInfo.swift` on iOS. Don't add long per-photo text to
  the list. Compression is done by the `evolved` edge proxy
  (`home-utils/evolved/nginx`), not by this repo's nginx.
- `api/client.js` is the only place that talks to the backend — all
  components call through it, never `fetch` directly. `API_BASE` defaults to
  `/api` (same-origin via the nginx proxy in prod, or Vite's dev proxy
  locally) and can be overridden with `VITE_API_BASE_URL`.
- **Theming**: every colour in `styles.css` is a CSS custom property
  defined in the two token blocks at the top of the file (`:root` = dark,
  the default; `:root[data-theme="light"]` = light) — don't hardcode a hex
  value in a rule, add or reuse a token. The handful of literal colours
  left are deliberate: things drawn *on a photo* (bounding boxes, the tile
  caption gradient, the modal's nav buttons) that must look the same in
  either theme. `theme.js` reads/writes the choice (`localStorage`,
  `data-theme` on `<html>`); `main.jsx` applies it before first render and
  the header's toggle button in `App.jsx` flips it. The logo (`Logo.jsx`) is
  an inline SVG component, not an image file, so the wordmark's colours
  can follow the theme too. The fire behind the wordmark is the exception:
  a pre-rendered seamless loop made by `bin/render-logo-flames.py` (a small
  fire simulation), committed as `web/src/assets/logo-flames*.webp` (animated,
  plus a still for reduced motion) and the Android splash's sprite sheet
  `res/drawable-nodpi/logo_flames.webp`. Don't edit those by hand; the frame
  rectangle is shared by the script, `Logo.jsx` and `SplashScreen.kt`. The web shows the still
  first: `Logo` fetches the 1.5 MB loop only once `animate` is set (the header
  passes `!isLoading`) and the thumbnails on screen have arrived.
- **Gallery** (`PhotoGrid.jsx`/`PhotoCard.jsx`): `App.jsx` hands
  `PhotoGrid` the *whole* filtered+sorted list (`visiblePhotos`, memoised)
  — there is no pagination. `PhotoGrid` renders the first `BATCH_SIZE` and
  reveals another batch whenever an `IntersectionObserver` sentinel at the
  bottom comes into view; that window is local state, so `App.jsx` bumps
  `gridGeneration` (PhotoGrid's `key`, via `resetGrid()`) on every
  filter/sort/search change to restart it from the top — but deliberately
  not when the list is merely reloaded after a sync. `groupBy` (chosen by
  `App.jsx` from the sort order: `"month"` for date sorts, `"folder"` for
  folder sorts, `null` for filename sorts and search results) splits the
  grid into sections with sticky headers; sections are runs of
  *consecutive* photos, so it's only valid when the list is sorted by the
  same thing. Whichever section header is currently stuck to the top of
  the viewport also carries a copy of the header's sidebar toggle
  (`onToggleSidebar`/`sidebarOpen` props), since the page header — and
  the toggle in it — has scrolled away by then; `PhotoGrid` works out
  which section that is from a rAF-throttled window scroll listener, and
  only re-renders when it changes. A tile has no filename caption (the filename is only the
  thumbnail's alt text, which is also how tests find a tile); everything
  shown on hover — frame, zoom, date/location strip, and the description
  tooltip after a 1s rest — is plain CSS on `.photo-card:hover`, with no
  hover state or timers in React. The tooltip (path, then description if
  any) sits beside the tile, to its right, or to its left when there's no
  room before the viewport edge. A `mouseenter` handler measures this and
  writes it straight to `data-tooltip-side` on the card. It deliberately
  doesn't use React state, so hovering still never re-renders anything. While the list is first loading,
  `App.jsx` renders shimmering `.photo-skeleton` tiles in its place.
  **Multi-select** is `PhotoGrid.jsx`'s `selection` state (ids + anchor +
  focus; no backend change): Ctrl/Cmd-click toggles, Shift-click and
  Shift+arrows select a range, plain arrows move a single selection, Escape
  or a plain click clears it. Arrow handling is off (`keysEnabled`) while the
  photo modal is open. Right-clicking a selected photo opens the tag menu for
  the whole selection (per-photo `tagPhoto`/`untagPhoto` calls, 8 in flight):
  a tag every photo has shows ✓ and removes from all, a partial one shows –
  and adds to the rest. Up/down move by the grid's column count over the flat
  list, so across a month/folder section boundary they're approximate.
- `App.jsx` holds top-level state: the photo list, loading/error, sync
  status, which top-level `view` is showing (`"gallery"` | `"manage"`),
  whether the sidebar is open, and the currently-selected directory filter
  (`null` = no filter). Composes `Sidebar.jsx`, `PhotoGrid.jsx`,
  `ManagementPage.jsx` (only one of the latter two renders at a time,
  based on `view`), and `PhotoModal.jsx`. `visiblePhotos` filters `photos`
  by `selectedDirectory` (a photo's directory is everything in its
  `filename` before the last `/`; the filter matches that directory *and*
  its subdirectories via a `startsWith` check) before handing them to
  `PhotoGrid.jsx` — the unfiltered `photos` list is still what's passed to
  `Sidebar.jsx` to build its directory tree from, so the tree itself never
  shrinks when filtered.
  `handleNavigateToPhoto(photoId)` (passed down to `ManagementPage.jsx`)
  looks the photo up in the already-loaded `photos` list, switches `view`
  back to `"gallery"`, and opens it in `PhotoModal.jsx` — it does nothing
  if the photo isn't found (e.g. deleted since the list was loaded) rather
  than fetching it separately.
- **Movies in the web UI** (`media.js`, `VideoPlayer.jsx`): `PhotoCard` shows a
  video-camera badge (`.photo-card-motion`, bottom-right, always visible) on
  `media_kind` `video` *and* `animated`, plus a video's length; a search-score
  badge on the same tile stacks above it. `PhotoModal` renders `VideoPlayer`
  (a native `<video controls>` streaming `originalUrl`, poster from the
  thumbnail) in place of the `<img>` for a video; the hover-zoom/face/chat-box
  machinery is `<img>`-only and simply doesn't apply (`imgRect` stays null),
  the "f" shortcut is ignored, and arrow keys belong to a focused `<video>`.
  On the element's `error` it falls back to the poster plus a download link —
  `canPlayType` is deliberately not consulted (Chrome says "" for
  `video/quicktime` but plays H.264 `.mov`). `VideoPlayer` is the one seam to
  swap in a WASM decoder later. An animated image is still an `<img>`.
- `Sidebar.jsx` is the collapsible left sidebar: a hamburger toggle button
  (always rendered, `aria-expanded`) plus a `position: fixed` panel+
  backdrop that only exist when open (`sidebar-open` class slides it in via
  `transform`; clicking the backdrop closes it). Contains, top to bottom:
  a directory tree built from `photos` by `buildTree()` (a nested
  `{children: {name: node}}` structure derived purely from each photo's
  `filename` — there's no dedicated directory concept in the API) rendered
  via `DirectoryTree.jsx`, and a "Manage" link at the bottom that calls
  `onManage` (→ `App.jsx` sets `view = "manage"`). `DirectoryTree.jsx` is
  recursive and self-contained: each node tracks its own expand/collapsed
  state locally (`useState`, uncontrolled) — only the *selected* directory
  (which filters the grid) is state lifted up to `App.jsx`. Clicking a
  directory's label selects it; clicking its separate chevron toggle
  expands/collapses without selecting, so browsing the tree and filtering
  the grid are independent actions.
- Sidebar presentation (`Sidebar.jsx`/`DirectoryTree.jsx`/`DateTree.jsx`):
  section headers, "All Images" and "Manage" carry a small inline SVG icon
  (`Sidebar.jsx`'s `Icon`, always `aria-hidden`); expand toggles are a
  single "›" glyph that `styles.css` rotates off the button's own
  `aria-expanded` rather than swapping +/− text. Per-row photo counts
  (`buildTree`/`buildDateTree` accumulate `count` on every node, subfolders
  included, matching what selecting that row filters to) are a `data-count`
  attribute rendered by a CSS `::after`, deliberately *not* text in the
  DOM: a row's accessible name stays just its label, and a count like "4"
  can't collide with a day-of-month label of "4".
  "By Tag" (between "By Date" and "By Album") lists `GET /api/tags`
  with each tag's `photo_count`; selecting one fetches
  `GET /api/tags/{id}/photos` (ids only) and `App.jsx` filters the loaded
  list by it, same shape as "By Individual". `App.jsx` reloads tags (and
  re-fetches the selected tag's ids) when the photo modal closes or the
  management page is left, since tags change in both places. The sidebar's contents
  keep a fixed 280px width while the `<aside>` animates open/closed — keep
  that in step with `.sidebar-open`'s width. "Search Results", the row under "All Images", is not a search box —
  search is done by asking the chat (`ChatWidget.jsx`). `App.jsx` keeps
  two pieces of state for it: `searchResults` (the active filter, `null`
  when another filter or none is selected) and `lastSearchResults` (the
  most recent search, `null` before the first), so clicking the row brings
  the last search back after browsing elsewhere; the row's count is the
  latter's length. Results stay in the order the search returned them and
  are never sorted or grouped. The site icon is
  `web/public/favicon.svg` — the logo's lantern without the wordmark, a
  hand-kept copy of `Logo.jsx`'s `LanternArt`; change both together.
  The wordmark's cursive face is Dancing Script, bundled through the
  `@fontsource/dancing-script` package (SIL OFL) rather than relying on a
  system cursive font, which differs wildly between operating systems.
- **Trips** (`trips.js`, `TripTree.jsx`, `TripHeader.jsx`, `TripMap.jsx`):
  "By Trip" in the sidebar (after "By Album") is `GET /api/trips` grouped by
  start year, with a "Show day outings" toggle (`localStorage`). Selecting a
  trip is `App.jsx`'s `selectedTrip` — same "clears the other filters" rule —
  and fetches `/trips/{id}/photos` (ids in the trip's own order, which
  `visiblePhotos` keeps instead of applying the sort control, which is hidden
  then) and `/trips/{id}/locations`. The gallery groups by `"day"`
  (`PhotoGrid`'s `groupBy`, read off the `created_at` string, not the
  browser's timezone). `TripHeader` sits above the grid with a collapsible
  `TripMap` (Leaflet, divIcon markers styled in `styles.css`, popups built
  from DOM nodes — never an HTML string, place names come from OSM). Clicking
  a stop sets `selectedStop` and narrows the gallery to that stop's
  `photo_ids`; highlighting a stop toggles a class rather than rebuilding the
  map (which would reset the user's pan/zoom). In jsdom tests, stub
  `L.polyline` (no SVG there). `TripHeader`'s Rename/Merge/Split/Dismiss
  panels call `App.jsx`'s handlers, which return promises: a rejection's
  message shows in the panel, which stays open. `PhotoGrid`'s right-click menu
  gains "Add to trip…" (any view; moves the photos), and inside a trip
  "Remove from this trip" and, for one photo, "Use as the trip's cover" —
  same promise/error contract as the tag items. `TripsManagement.jsx` is the
  Manage page's Trips section: the "Is this home?" prompt (while any home is
  unconfirmed), home edit/add/remove forms (coordinates; no map picker yet), a
  make-a-trip-by-date-range form, and dismissed trips with Restore. It reloads
  when a trips job ends, because detection replaces unconfirmed homes.

- **Job status.** Only the duplicate search is a job the web app starts.
  `App.jsx` polls `GET /api/jobs` (1s while it runs or the Manage page is open)
  and hands the snapshot to `ManagementPage.jsx` as `jobs`. `JobControl.jsx`
  renders it: start button, or "Cancel" (`POST /api/jobs/cancel`) plus the
  progress bar, then a disabled "Cancelling" until the server releases the slot.
  "Done" text shows ~2s after the page sees the job end; errors stay until the
  next run. There is no Refresh/sync button anywhere (the sidebar's old one and
  `SyncStatus.jsx` are gone): the Manage page just says the other jobs run from
  `bin/luminary-worker.sh`. Photos indexed by a worker run show up on the next
  page load.
- `ManagementPage.jsx` (reached via the sidebar's "Manage" link,
  `view === "manage"` in `App.jsx`) is the individuals catalog's full
  CRUD surface, plus the duplicate search (see above), tags, groups, trips
  homes (`TripsManagement.jsx`, no Rebuild button: the worker's `trips` step does
  it) and purge. The refresh buttons (sync, descriptions, locations, pets, trips,
  full face refresh) were removed when those jobs moved to the worker. An
  add-person form, then one `<li>` per
  individual: a chevron toggles its accordion open (lazily fetching
  `GET /api/individuals/{id}/faces` the first time, cached afterward in
  `facesByIndividual` keyed by id — a key's *absence* means "not fetched
  yet", distinct from an empty array), Rename swaps the name for an inline
  input (Save/Cancel), Delete removes the individual entirely. Each
  accordion lists every face tagged to that person — manual or auto,
  `TaggedFace.tag_source` drives a small "auto" badge — as a clickable
  thumbnail (`onNavigateToPhoto(face.photo_id)`, bubbling up to `App.jsx`)
  plus a small "×" remove button that untags (`DELETE /api/faces/{id}/tag`)
  without deleting the underlying detection.
- Tests mock the API client module rather than hitting a real server (see
  `App.test.jsx`) to cover loading, empty, populated, error, and sync-progress
  states; the sync-progress test uses fake timers (`vi.useFakeTimers()` +
  `vi.advanceTimersByTimeAsync`) to drive the 1s poll loop deterministically.
- `PhotoModal.jsx` (opened by clicking a photo card) is a two-pane layout
  filling most of the viewport (`.photo-modal`: 94vw × 92vh) — a large
  image pane plus a sidebar composing `PhotoMap.jsx`. Chat is not part of
  the modal (see `ChatWidget.jsx` below); the modal only draws the
  `chatBoxes` prop `App.jsx` passes it. Stacks vertically under 700px width. It opens by scaling up out of the
  clicked tile (`origin` prop → `--modal-origin-x/y`, see the comment on
  `.photo-modal` in `styles.css`, whose 3vw/4vh offsets are tied to the
  modal's size). The optional `photos`/`onNavigate` props (`App.jsx`
  passes `visiblePhotos`) enable stepping between photos: left/right arrow
  keys, edge buttons, and a filmstrip of neighbours under the image.
  The filmstrip (`Filmstrip.jsx`) scrolls through the whole list without
  opening anything: drag with the secondary button (two-finger press on a Mac)
  or use the wheel / two-finger swipe. It renders a window around its middle,
  padded with spacers past the ends, and returns to the open photo when that
  changes.
  Escape closes it. All of the modal's key handling ("f" included) lives
  in one `keydown` listener that ignores keys typed into an input/
  textarea/select — add new shortcuts there, behind that same guard.

  Pressing "f" also drives manual face tagging (`people.py`'s backend --
  see its CLAUDE.md entry above): once face boxes are shown, right-mouse-
  down (`event.button === 2`) on one opens a small viewport-fixed menu
  (`.face-tag-menu`) listing catalogued individuals, anchored at the
  mousedown position via `tagMenu` state; `.photo-modal-bbox-face` has
  `pointer-events: auto` (overriding the `none` the read-only chat/stored
  overlays use) specifically so this mousedown can land on it. Right-click
  rather than middle-click: a Mac trackpad's two-finger click is a
  secondary click at the OS/DOM level (button 2, firing a "contextmenu"
  event), never a true middle click (button 1) — there's no trackpad
  gesture that produces that at all. `handleFaceContextMenu` suppresses
  the browser's native context menu, but only on the face box element
  itself (via `onContextMenu`), so right-click still works normally
  everywhere else in the modal (e.g. to save the photo). While the
  button stays down, each menu item's plain `onMouseEnter`/`onMouseLeave`
  (hover events fire independent of button state) sets `tagMenu.hoveredId`
  to highlight it. Releasing the button is handled by a `window` "mouseup"
  listener, not an element handler — the cursor is typically over a menu
  item, not the original face box, by the time it's released. That
  listener is attached/detached only when the menu opens/closes (a
  `menuOpen` boolean dependency), not on every hover change, to avoid
  re-registering it on every mousemove; it reads the *current* hoveredId
  via `tagMenuRef` (a ref mirrored alongside the `tagMenu` state through a
  `setTagMenu` wrapper) rather than a stale closure over the state at
  attach time. Releasing over a highlighted name calls `client.js`'s
  `tagFace(faceId, personId)`; releasing over nothing (or outside any
  item) just closes the menu with no API call. A tagged face gets a
  distinct border color (`.photo-modal-bbox-face-tagged`) and the
  individual's name as a label. Every face box, tagged or not, also shows
  `faces.detection_confidence` (see `recognition.py`'s entry above) as a
  rounded percentage via a second, bottom-anchored label
  (`.photo-modal-bbox-score`, distinct from `.photo-modal-bbox-label`'s
  `top: -1.5rem` positioning so the two never overlap on the same box) —
  omitted entirely when `null` (a face detected before this column
  existed). The modal's own "People" section (gated
  on `showFaces`, same as the box overlay) only supports adding a new
  individual (a plain name input/button calling `client.js`'s
  `createIndividual`) — renaming/deleting an individual, and browsing/
  untagging every face tagged to them, is `ManagementPage.jsx`'s job (see
  its CLAUDE.md entry above), not this modal's.

  Separately, a "People in this photo" panel (always visible once a photo
  is open — *not* gated on `showFaces`, unlike the catalog-wide "People"
  section above and the box overlay itself) lists every distinct
  individual present in the open photo, manual or auto-tagged alike
  (dedup'd from `faceBoxes` by `person_id`), with a small "auto-detected"
  badge when `tag_source === "auto"`. Because this panel needs
  `faceBoxes`/`individuals` regardless of whether the user ever presses
  "f", those two fetch effects trigger as soon as `photo?.id` is set, not
  only when `showFaces` becomes true (an earlier version gated them both
  behind `showFaces`) — `showFaces` now only controls whether the
  bounding-box overlay (and the catalog-wide "People" section above)
  render, not whether the underlying data is fetched.
- `PhotoMap.jsx` renders an interactive map (Leaflet + OpenStreetMap tiles,
  no API key) centered on `photo.latitude`/`photo.longitude`, or a "No
  location data" placeholder when either is null. Leaflet's default marker
  icon path doesn't resolve through Vite's bundler by default — the PNG
  assets are imported explicitly and wired via `L.Icon.Default.mergeOptions`
  at module load; don't drop that if touching this file.
- `ChatWidget.jsx` is the floating chat, rendered once by `App.jsx`: a
  launcher button fixed to the viewport's bottom-right corner that opens a
  popup holding `PhotoChat.jsx`. It sits above the photo modal's overlay
  (`.chat-widget`'s `z-index`), so it's usable while a photo is open.
  `App.jsx` passes it `selectedPhoto` — with a photo open the model is
  shown it; with none the chat is about the library (`POST /api/chat`).
  Two things come back up from it. Boxes the model located in the open
  photo (`chat.py`'s `locate_object` tool) are lifted into `App.jsx`'s
  `chatBoxes` state and handed to `PhotoModal.jsx` to draw. The search
  list a library search built (`{id, filename, score}` entries, best
  score first) goes to `handleSearchResults`, which looks the ids up in
  the already-loaded `photos` list (ids not in it are skipped), copies
  each photo with its `search_score`, clears every other filter, closes
  the open photo, switches to the gallery and shows them as "Search
  Results". `PhotoCard.jsx` shows `search_score` as a percentage badge in
  the tile's bottom-right corner (`.photo-card-score`, always visible,
  not hover-only). `App.jsx` hands the same list back down as
  `searchList` (`chatSearchList`), and `PhotoChat.jsx` sends it with
  every message so the model's tools can filter or truncate it.
  The popup is hidden (`hidden` attribute), not unmounted, when closed, so
  the conversation survives closing and reopening it.
  The launcher's icon (`LuminaryBubble`) is a speech bubble drawn as the
  logo's luminaria on a black disc, in `Logo.jsx`'s lantern palette
  (literal colours, same in both themes); its halo animates via CSS, not
  SMIL, so the reduced-motion block stills it.
- `PhotoChat.jsx` talks to the chat API via `client.js`'s
  `chatAboutPhoto(photoId, message, history, onChunk)` — `photoId` may be
  `null`, which posts to `/api/chat` instead of `/api/photos/{id}/chat`.
  There is no backend picker and no search form: whether to search the
  library, or the open photo for an object, is the chat model's call,
  server-side (see `chat.py`'s "Tools"). An empty message is never sent.
  Message history sent on each call is built from the component's own
  local `messages` state (oldest first) — there's no server-side
  conversation state, each request carries the full relevant history
  itself. `messages` holds `{role, text}` turns and, between them, a
  `{role: "tool", index, name, arguments, status}` row per tool the model
  called: added on the `"running"` event (`onTool`, `chatAboutPhoto`'s
  sixth argument), updated in place on `"done"`, rendered as
  `.photo-chat-tool` (spinner, then a tick; `describeToolCall` turns the
  tool name + arguments into "Searching for photos of “beach”").
  `toHistory()` drops those rows and merges assistant bubbles a tool call
  split in two back into one message, since some chat templates reject two
  assistant turns in a row. The conversation deliberately does *not* reset
  when `photoId` changes: a search closes the open photo to show its
  results, and resetting would wipe the very reply that announced them.
  Only the boxes are cleared on a photo change. A failed request (e.g. the
  `503` "not configured" case) surfaces `err.message` in a `role="alert"`
  element rather than silently dropping the user's message. Boxes that
  come back with a reply go up through `onBoxesChange` (cleared again as
  soon as the next message is sent); a non-`null` `searchResults` goes up
  through `onSearchResults`.

  `chatAboutPhoto` itself (in `client.js`) reads the response by its
  `content-type`: the event stream (`application/x-ndjson`, every
  successful reply) incrementally via `getReader()`/`TextDecoder`, split
  into JSON lines (keeping an unfinished trailing line for the next read),
  invoking `onChunk` per `text` event and `onTool` per `tool` event and
  keeping the latest `boxes` and `search_results`, resolving to
  `{reply, boxes, searchResults}` at the end; a JSON body is an error (or
  a whole reply, still handled). In `PhotoChat.jsx`, `handleSubmit`'s
  `onChunk` grows the assistant message at the *end* of the list, or
  starts a new one when the list ends in anything else (the user's
  message, or a tool row — so text after a tool call gets its own bubble
  below it). Both updaters are pure functions of the previous state (no
  ref tracking an index): React StrictMode runs updaters twice.

## iOS app (`luminary-ios/`)

Native SwiftUI app for iPhone and iPad giving the web app's **guest**
experience (browse, filter, view, chat by voice or text; no editing, no Manage). It talks to
the same `/api` (never `/api/remote/*`), so an API change to a route it reads
must keep `API/Models.swift` decoding. Dark theme only.

- Flow: splash (each cold launch) -> server address if none saved ->
  `GET /api/auth/session` -> sign-in if `authenticated` is false (password, or
  SSO in a `WKWebView` whose session cookie is copied to
  `HTTPCookieStorage`) -> gallery. `AppModel.swift` owns this.
- The viewer (`Views/PhotoViewer.swift`) pages sideways; each page (`PhotoScreens` in
  `PhotoPage.swift`) is two screens stacked vertically, the picture then its details
  (`PhotoInfo.swift`; two columns from 700pt), snapping between them. The details map takes no
  gestures, so a swipe over it still scrolls.
- `Library/` is the port of `App.jsx`/`Sidebar.jsx`'s filtering, trees, sorting
  and grouping as pure functions (tested in `LuminaryTests`); a new sidebar
  filter in the web app needs its twin here. Dates are read off the timestamp
  string (wall clock), never converted to the phone's time zone.
- Like the web `Logo.jsx`, `Views/Logo.swift` shares the flame frame rectangle
  with `bin/render-logo-flames.py`, which writes its sprite sheet.
- **Chat** (`Chat/`, `Views/ChatView.swift`; the mic button in the gallery and the viewer) uses
  the web's chat endpoints and NDJSON events, so a new event, tool name or library-link kind needs
  its twin in `Chat/ChatProtocol.swift`. `VoiceRecorder` transcribes **on the device**
  (`SpeechAnalyzer`; audio is never stored or sent), `Speaker` reads replies to dictated
  questions aloud. The conversation and search list live on `LibraryModel.chat`; results are the
  `.search` filter, in the server's order.
- SSO uses `ASWebAuthenticationSession` (`LoginView.swift`), not a web view: the app sends a PKCE
  `app_challenge` to `/auth/oidc/login`; the callback ends at `luminary://auth?code=` (a sealed,
  60s code carrying the principal, no session) and the app POSTs code + verifier to
  `/auth/oidc/app-session` (`PUBLIC`), which sets the normal session cookie. `oidc.py`:
  `app_code`/`redeem_app_code`.
- `Info.plist` allows plain HTTP, since the server address is user-entered.
- Tests: `xcodebuild -workspace luminary-ios/Luminary.xcworkspace -scheme
  Luminary -destination 'platform=iOS Simulator,name=iPhone 18 Pro' test`.

## Container builds and proxying

- **Thumbnail cache** (`web/nginx.conf.template`): `/api/photos/{id}/thumbnail?v=...`
  is cached by nginx (`proxy_cache`, 30 days, the URL is the key; no `?v=` = not
  cached). A cache hit skips the API, so each request first runs `auth_request`
  against `GET /api/about` (`USER` policy, no DB) -- keep that probe pointing at
  a cheap route that refuses unauthenticated callers. `/api/remote/*` is untouched.
  The cache directory is `/var/cache/nginx/thumbnails`; the web chart's
  `persistence` (a PVC, on in `values-k3s.yaml`, off by default/OpenShift) mounts
  it so the cache survives restarts, and switches the web Deployment to
  `Recreate` (RWO volume). The `fsGroup: 101` there is for nginx-unprivileged.
- `web/Containerfile` is a multi-stage build: Vite build stage, then an
  unprivileged nginx image serves the static bundle. `nginx.conf.template` is
  `envsubst`'d at container start using `API_PROXY_TARGET`, so the same image
  can point at any API service URL without rebuilding — don't hardcode the
  API address into the built JS; `VITE_API_BASE_URL` is a build-time value,
  `API_PROXY_TARGET` is the runtime nginx target.
- `api/Containerfile` is `python:3.12-slim`-based. It bakes the ML model
  weights into `/opt/model-cache` by running `api/download_models.py`, the
  same script `make install-models` runs against `target/model-cache`;
  `run-api` reads that cache offline unless `LUMINARY_USE_MODEL_CACHE=0`.
  Keep the model list in that one script — don't re-inline it in either.

## Deployment

`deploy/helm/luminary` is the single chart deploying both components
(Deployment+Service+Route per component, plus a PVC for API photo storage).
`deploy/argo-app.yaml` is an ArgoCD `Application` tracking this repo's chart
path with automated sync. `deploy/Jenkinsfile` builds both Containerfiles,
archives images as build artifacts, then pushes to
`registry.home.glroland.com/luminary/`. When changing image build steps or
tags, keep the Jenkinsfile, Helm `values.yaml` defaults, and README's example
`helm upgrade` flags consistent with each other.

## Server security policy (required)

`home-utils/evolved/SECURITY.md` (`~/Projects/github.com/home-utils/evolved/`)
governs external access to the `evolved` server, including this app's exposure
and sign-in. Read it before changing deployment, proxy, auth or network
settings; warn and stop rather than break it. Adding new (internal-only) apps
is not a breach.
