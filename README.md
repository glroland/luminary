# Luminary

A simple photo browser: index an existing photo library, browse it in a
gallery, view full-size. Built as two independently deployable components —
a React single-page app and a Python API — each shipped as its own container
image and deployed together via Helm/ArgoCD on OpenShift (or Helm on k3s).

**The API never writes to, modifies, or deletes anything on the configured
photos backend, under any circumstance.** It only reads from it (to list,
thumbnail, and serve originals) and indexes what it finds into its own
Postgres database. There is no upload endpoint that writes a file there,
and deleting a photo through the API only removes it from the index — it
never touches the source file. See "Data safety" below.

## Architecture

```
                     ┌─────────────────────────┐
  Browser  ───────▶  │  web (React SPA, nginx) │
                     │   - serves static build │
                     │   - proxies /api/* ───┐ │
                     └────────────────────────┼─┘
                                               ▼
                                 ┌──────────────────────────┐
                                 │  api (FastAPI, Python)    │
                                 │   - original + thumbnail  │──┐
                                 │     files on disk (PVC)   │  │
                                 └──────────────────────────┘  │
                                               │                │
                                               ▼                │
                                 ┌──────────────────────────┐  │
                                 │  Postgres (external,     │◀─┘
                                 │  not part of this chart) │
                                 │   - photo metadata +     │
                                 │     thumbnails            │
                                 └──────────────────────────┘
```

- **web** — a React single-page app (built with Vite). In production it is
  served as a static bundle by an unprivileged nginx container, which also
  reverse-proxies `/api/*` to the API service so the browser only ever talks
  to one origin.
- **api** — a FastAPI service exposing a small REST API for photo metadata
  and files. It indexes an existing, externally-managed photo library (read
  only — see "Data safety") into Postgres, which also holds generated
  thumbnails; the library itself can be a local path, an NFS mount (backed
  by a PersistentVolumeClaim in the cluster), S3, SMB, or read-only HTTP(S).
  The Postgres server is remote and managed independently of this repo's
  Helm chart/ArgoCD app — see "Database" below.
- The two components know nothing about each other beyond the `/api` HTTP
  contract, and ship as separate container images so they can be built,
  versioned, and scaled independently.

## Repository layout

```
web/                  React single-page application
  src/                application source
  Containerfile       multi-stage build: Vite build -> nginx-unprivileged
  nginx.conf.template  reverse proxy config (envsubst'd at container start)

api/                  Python API
  src/app/            application source (FastAPI)
  tests/              pytest test suite
  Containerfile       python:3.12-slim runtime image

db/                   SQL to provision/tear down the Postgres database +
                      role the API uses -- see "Database" below

deploy/
  helm/luminary/      Helm chart deploying both components to OpenShift
  argo-app.yaml       ArgoCD Application pointing at the Helm chart
  Jenkinsfile         Jenkins pipeline: build, package, and push both images

Makefile             install / test / build / deploy / db helpers
target/               (generated, gitignored) local venv and pytest cache --
                      see "Local development"
```

## API

Every route except `/api/health` and `/api/auth/*` needs a session (or guest
mode); anything that changes data, plus everything the Manage page uses, is
admin-only — see "Authentication" under Configuration and
[docs/security.md](docs/security.md).

| Method | Path                       | Description                        |
|--------|----------------------------|-------------------------------------|
| GET    | `/api/health`              | Liveness/readiness check            |
| GET    | `/api/auth/session`        | Who the caller is: `{auth_enabled, guest_mode, authenticated, role, display_name, methods, signed_in}` |
| GET    | `/api/auth/oidc/login` `/callback` `/logout` | Keycloak sign-in/out redirects (only in `oidc` mode, otherwise `404`) |
| POST   | `/api/auth/login`          | `{password}` → sets the session cookie (admin or guest by password); `401` if wrong, `429` if throttled |
| POST   | `/api/auth/logout`         | Clears the session cookie |
| GET    | `/api/photos`               | List indexed photo metadata         |
| POST   | `/api/photos`               | Always `403` — uploads are disabled; see "Data safety" |
| GET    | `/api/photos/{id}`          | Get metadata for one photo          |
| GET    | `/api/photos/{id}/thumbnail`| Thumbnail JPEG (served from Postgres) |
| GET    | `/api/photos/{id}/original` | Original file, streamed from the photos backend (a video honours `Range`, answering `206`) |
| DELETE | `/api/photos/{id}`          | Remove a photo from the index only — does not touch the source file |
| POST   | `/api/chat`                 | Chat with no photo open — same request/response as below; this is how the library is searched |
| POST   | `/api/photos/{id}/chat`     | Chat with a photo open — `{message, history, search_list}` → a streamed `application/x-ndjson` body of events (tool calls as they happen, the reply, boxes, search results); see "Chat and search" below |

### The worker: every background job

The API does not run background jobs and keeps no job state, so it can be
scaled out. (The one exception, for now, is the Manage page's **Identify
Duplicates**, whose progress and result live in the memory of the API replica
that ran it.) Everything else runs in a separate, slimmer **worker** container
(`api/Containerfile.worker`; `make build-worker`) that does its work once and
exits. Start it from a shell script, by hand or from any scheduler:

```bash
bin/luminary-worker.sh                  # the whole chain, then exit
bin/luminary-worker.sh sync             # just the library sync
bin/luminary-worker.sh sync trips       # several steps, in the order given
bin/luminary-worker.sh faces --full     # destructive full face refresh
bin/luminary-worker.sh recheck          # report automatic tags that no longer match
bin/luminary-worker.sh pets --rescan    # scan every photo for pets again
bin/luminary-worker.sh backfill locations descriptions --rescan  # redo it all (slow)
bin/luminary-worker.sh --list           # the steps and what they do
```

Every argument goes to the container unchanged (`podman run luminary-worker
<args>`); with none it runs the default chain: `backfill` (create missing
tables/columns, fill derived columns), `sync` (the only way photos enter the
index: scans `LUMINARY_PHOTOS_URI` for jpg/jpeg/png/gif/webp/bmp/tif/tiff/
heic/heif, and movies, inserting new files, updating changed ones, dropping
rows for files that are gone; if it finds no files at all while the index has
some, it deletes nothing and fails), `locations`, `trips`, `pets`, `faces`
(incremental matching), `descriptions`. A step that fails stops the chain
(`--keep-going` runs the rest). `--full` (faces) and `--rescan` (`backfill`,
`locations`, `pets`, `descriptions`) must name their step: neither is ever
implied by the default chain.

A run only does model work for what changed, so one with nothing new finishes
quickly. Before starting, each step logs how many photos it has to process, and
progress lines estimate the time left. `--rescan` redoes everything in the
named steps: every note embedding, location lookup, pet scan or description.
`pets --rescan` re-creates pet boxes, so pet tags on them are lost.

`faces` only tags untagged faces. `recheck` reports which automatic tags no
longer match your manual ones; it changes nothing.

See [docs/worker.md](docs/worker.md) for how each step works, how to get a new
image and how to force work.

`bin/luminary-worker.sh` is configured by environment variables (image,
container engine, an env file, a read-only photos mount: see the header of the
script). By default it reads `~/luminary-worker.env`, which can hold both the
container's settings and the script's own (photos mount, engine arguments), so a
cron entry is just the script's path. It passes the container's exit code
straight through:

| Exit | Meaning |
|------|---------|
| 0    | everything ran and completed |
| 1    | a step failed outright (the log names it; `--keep-going` still ends with 1) |
| 2    | bad arguments |
| 3    | everything ran, but some files could not be processed (named in warnings) |
| 75   | another worker is already running (a Postgres advisory lock; nothing was done) |
| 130 / 143 | stopped by SIGINT / SIGTERM; the job stops cleanly at its next checkpoint |

The log goes to stdout/stderr: a line per step start and result with timings,
a progress line every `LUMINARY_WORKER_PROGRESS_SECONDS` (default 30; 0 =
off), per-file warnings with the path and traceback, and a final summary.
Locally, `make run-worker ARGS="sync trips"` runs the same thing against the
dev database without a container.

### Data safety

**The API has no code path that writes to, creates in, or deletes from the
configured photos backend — this holds regardless of what
`LUMINARY_PHOTOS_URI` points at**, including a real, irreplaceable photo
library on NFS/SMB/S3:

- `POST /api/photos` (upload) always returns `403` without touching the
  backend. There is no server-side code that opens a file there for
  writing.
- `DELETE /api/photos/{id}` only deletes the Postgres row for that photo.
  If the source file is still there, the next sync re-indexes it.
- The worker's `sync` only reads from the backend (`fs.find`/`fs.info`/
  `fs.open(..., "rb")`) to build the index; it never calls a write, delete,
  or directory-creation method on it.

For defense in depth beyond the application layer, also consider mounting
or connecting to the share with read-only credentials at the infrastructure
level (e.g. a read-only SMB account, a read-only S3 IAM policy, or an
NFS export with the `ro` option).

Configuration (environment variables):

| Variable                  | Default            | Purpose                              |
|----------------------------|---------------------|---------------------------------------|
| `LUMINARY_PHOTOS_URI`      | `/data/photos`      | The photo library to index (read-only) |
| `LUMINARY_PHOTOS_USERNAME` | *(none)*            | Backend auth — see below               |
| `LUMINARY_PHOTOS_PASSWORD` | *(none)*            | Backend auth — see below               |
| `LUMINARY_PHOTOS_KEEPALIVE_SECONDS` | `60` | SMB only: how often the session is checked/kept alive (`0` = off) |
| `LUMINARY_DATABASE_HOST`   | `localhost`         | Postgres host — see "Database" below  |
| `LUMINARY_DATABASE_PORT`   | `5432`              | Postgres port                          |
| `LUMINARY_DATABASE_POOL_MIN` / `_POOL_MAX` / `_POOL_TIMEOUT` | `2` / `32` / `30` | Connection pool size, and seconds a request waits for a free connection. Keep `_POOL_MAX` below Postgres's `max_connections` |
| `LUMINARY_DATABASE_NAME`   | `luminary`          | Postgres database name                |
| `LUMINARY_DATABASE_USER`   | `luminary`          | Postgres role                          |
| `LUMINARY_DATABASE_PASSWORD` | *(none — required)* | Postgres role's password          |
| `LUMINARY_CORS_ORIGINS`    | `*`                 | Comma-separated list of allowed origins (credentialed only when not `*`) |
| `LUMINARY_AUTH_MODE`       | *(follows `LUMINARY_AUTH_ENABLED`)* | `off` (everyone admin), `password` (shared passwords) or `oidc` (Keycloak SSO) — see "Authentication" |
| `LUMINARY_OIDC_ISSUER` / `_CLIENT_ID` / `_CLIENT_SECRET` | *(none — required with `oidc`)* | Keycloak realm URL, client id and secret |
| `LUMINARY_OIDC_ADMIN_GROUP` / `_EDITOR_GROUP` / `_GUEST_GROUP` | `/luminary-admins` / `-editors` / `-guests` | Keycloak groups granting each role (claim: `LUMINARY_OIDC_GROUPS_CLAIM`, default `groups`) |
| `LUMINARY_PUBLIC_URL`      | *(from `X-Forwarded-*`)* | Public URL incl. any path prefix; builds the OIDC redirect URI |
| `LUMINARY_AUTH_ENABLED`    | `false` (Helm: `true`) | Enforce roles — see "Authentication" below. Off: everyone is an admin |
| `LUMINARY_GUEST_MODE_ENABLED` | `false` (Helm: `true`) | With auth on: visitors with no session browse read-only as guests; off: everyone must sign in |
| `LUMINARY_GUEST_HOSTS` | empty (all) | Comma-separated hostnames on which guest mode applies; requests naming any other host (`X-Luminary-Host`, else `X-Forwarded-Host`, else `Host`) must sign in. The edge proxy must overwrite `X-Luminary-Host` |
| `LUMINARY_ADMIN_PASSWORD`  | *(none — required with auth)* | Password that signs in as an admin |
| `LUMINARY_GUEST_PASSWORD`  | *(none — optional)* | Password that signs in as a guest |
| `LUMINARY_EDITOR_PASSWORD` | *(none — optional)* | Password that signs in as an editor (may correct face tags; see "Authentication") |
| `LUMINARY_SESSION_SECRET`  | *(none — required with auth)* | 16+ random characters; signs session cookies |
| `LUMINARY_SESSION_TTL_HOURS` | `12`              | Session lifetime |
| `LUMINARY_SESSION_COOKIE_SECURE` | `auto`        | `true`/`false`/`auto` (Secure over HTTPS) |
| `LUMINARY_LOG_LEVEL`       | `INFO`              | Python logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |
| `PORT`                     | `8080`              | Port uvicorn listens on                |

### Authentication

Three roles. A **guest** can browse everything (gallery, viewer, sidebar
trees, the search chat) but change nothing. An **editor** can also correct
face tagging (tag/untag faces of existing individuals in the viewer, and in
the Faces page behind the person icon in the header, which also confirms
automatic tags: see "Confirming automatic tags") but cannot create
individuals or groups or change anything else. An **admin** has the full app,
including the Manage page and every background job. With
`LUMINARY_AUTH_ENABLED` off (local development) everyone is an admin.

| Auth | Guest mode | What a visitor gets |
|------|------------|---------------------|
| off  | n/a        | Admin, no sign-in |
| on   | on         | Guest with no sign-in; "Sign in" with the admin password for admin |
| on   | off        | A login screen: admin password → admin, editor password → editor, guest password → guest, anything else is refused |

The rules are enforced in the API (every route is in `auth.ROUTE_POLICY`;
a route not listed is refused) and mirrored in the GUI, which hides what a
role can't use. The chat's tools run with the caller's role, so the LLM
can't be used to get around it. The Helm chart turns auth and guest mode
on; `deploy/create-secrets.sh` creates the `luminary-auth-credentials`
Secret (admin password, optional editor and guest passwords, generated session
secret). To try it locally, e.g. `make run-api LUMINARY_AUTH_ENABLED=true
LUMINARY_GUEST_MODE_ENABLED=true LUMINARY_ADMIN_PASSWORD=... LUMINARY_SESSION_SECRET=...`.
**Single sign-on.** With `LUMINARY_AUTH_MODE=oidc`, people sign in through
Keycloak (authorization-code flow with PKCE, handled by the API) and their role
comes from their Keycloak groups (`/luminary-admins`, `/luminary-editors`,
`/luminary-guests`; the highest wins; a user in none is refused). The shared
passwords are then switched off. The Keycloak client checklist, the Helm values
and `deploy/create-secrets.sh` (which asks for the client secret instead of the
passwords) are in [docs/security.md](docs/security.md#single-sign-on-keycloak--oidc).
For local development leave the mode unset (everyone is admin) or use `password`.

Full design and threat notes: [docs/security.md](docs/security.md).

### Authenticating to the photos backend

Credentials are kept **out of `LUMINARY_PHOTOS_URI`** — don't write
`smb://user:pass@host/...` — so the URI itself stays safe to log, default
in a Makefile, or commit. Instead:

- **SMB/CIFS**: set `LUMINARY_PHOTOS_USERNAME` / `LUMINARY_PHOTOS_PASSWORD`;
  the API passes them to `smbprotocol` directly. If your share needs a
  specific domain, qualify the username (e.g. `DOMAIN\alice`).
- **S3**: nothing to configure here — `s3fs`/`boto3` already pick up the
  standard `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`/`AWS_SESSION_TOKEN`
  env vars or an IAM role automatically.
- **Local path / NFS**: no credentials — access is controlled by the mount
  itself (see "Data safety" above for the `ro` export recommendation).

In Kubernetes, source `LUMINARY_PHOTOS_USERNAME`/`_PASSWORD` from a `Secret`
via `valueFrom.secretKeyRef` rather than a plain value in `values.yaml` —
the Helm chart's `api.env.photosCredentialsSecret` (see
`deploy/helm/luminary/values.yaml`) does this.

The API logs to stdout via Python's standard `logging` module: sync
start/completion (with counts), per-file failures during sync (a file that
can't be read/thumbnailed is logged and skipped rather than failing the
whole sync), rejected upload attempts, database errors, and any unhandled
request error (via a global exception handler, so nothing fails silently
with just a bare 500). `LUMINARY_PHOTOS_URI` is logged once at startup with
any embedded credentials redacted.

`LUMINARY_PHOTOS_URI` is resolved with [fsspec](https://filesystem-spec.readthedocs.io/),
so it accepts any of the following:

| Backend          | Example                                 | Notes                                   |
|-------------------|------------------------------------------|-------------------------------------------|
| Local path / NFS  | `/data/photos`                          | NFS works by mounting the share at the OS level (e.g. the PVC below) and pointing here — there's no separate NFS protocol handler |
| Explicit local    | `file:///data/photos`                   | Same as above, spelled out               |
| Amazon S3         | `s3://my-bucket/photos`                 | Credentials via standard AWS env vars/IAM role |
| SMB/CIFS          | `smb://user:pass@server/share/photos`   | Pure-Python client, no OS-level mount needed |
| HTTP(S)           | `https://host/photos`                   | Read-only, and the worker's `sync` needs directory-listing support, which plain HTTP(S) servers generally don't have |

### Database

Photo metadata and generated thumbnails live in Postgres — a server that
already exists and is managed independently of this repo's Helm
chart/ArgoCD app (it's never stood up by `make build`/`helm install`, and
there's no PVC for it). Point `LUMINARY_DATABASE_HOST`/`_PORT`/`_NAME`/
`_USER`/`_PASSWORD` at it; the API connects with those on every request (no
connection pooling), same as it does to the photos backend.

There are three databases, typically all on the same server. `luminary-dev`
and `luminary-unittest` always share the one `luminary` role; prod's own
database can share it too, or use its own distinct role (see `make
db-create` below):

| Database            | Used by                                  |
|-----------------------|-------------------------------------------|
| `luminary-dev`        | `make run-api` (local development)       |
| `luminary-unittest`   | `make test-api` (truncated between every test — see "Testing" below) |
| *(whatever you pick)* | Prod — named in the `database` key of the Secret `values.yaml`'s `api.env.databaseCredentialsSecret` points at, used by the Helm deployment |

`db/` holds the SQL to provision and tear them down:

| File                          | Run as                     | Purpose                                 |
|--------------------------------|-----------------------------|------------------------------------------|
| `db/create_db_and_user.sql`   | a Postgres superuser, against the `postgres` maintenance DB | Creates one database + the shared role, if it doesn't exist yet (idempotent) — run once per database |
| `db/create_extensions.sql`   | a Postgres superuser, against the *target* database | Installs the `pgvector` extension (idempotent) — needed for `photo_embeddings.embedding`/similarity search (see "Similarity search" below); run once per database, after `create_db_and_user.sql` and before `create_tables.sql` |
| `db/create_tables.sql`        | the app role, against one app database | Creates `photos`/`faces` in that database (idempotent; also run automatically on every API startup by `database.init_db()`) |
| `db/drop_database.sql`       | a Postgres superuser, against the `postgres` maintenance DB | Drops one database (destructive) — run once per database, **before** `drop_role.sql` |
| `db/drop_role.sql`           | a Postgres superuser, against the `postgres` maintenance DB | Drops the shared role (destructive) — Postgres refuses this while the role still owns any database |
| `db/update.sql`               | the app role, against one app database | Staging area for the next incremental schema change (`ALTER TABLE`/`CREATE TABLE IF NOT EXISTS`/etc.) — applied by `make db-update` without a full drop/rebuild, which empties this file once it succeeds against both `luminary-dev` and `luminary-unittest`; currently holds the `faces.tag_source` manual-tag backfill and the `photos.location_name` column addition, for any database (e.g. prod's own, provisioned separately — see below) that hasn't had the current `create_tables.sql` applied to it yet |

See [`docs/database-schema.md`](docs/database-schema.md) for the `photos`/
`faces` table/column reference.

```bash
make db LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password>       # create luminary-dev + luminary-unittest
make db-recreate LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password>  # drop + recreate, destructive
make db-drop LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password>  # drop only
make db-update                                                      # apply db/update.sql in place, no drop/rebuild
```

`db`/`db-recreate`/`db-drop`/`db-update` only ever touch `luminary-dev`/
`luminary-unittest` (`LUMINARY_DATABASE_NAME`/`LUMINARY_TEST_DATABASE_NAME`).
Prod's own database is provisioned separately, once, with `make db-create`,
which takes the database name/role as input instead of assuming the
shared dev `luminary` role:

```bash
make db-create \
  LUMINARY_CREATE_DB_NAME=luminary-prod \
  LUMINARY_CREATE_DB_USER=luminary-prod \
  LUMINARY_CREATE_DB_PASSWORD=<password> \
  LUMINARY_DATABASE_ADMIN_PASSWORD=<superuser password> \
  LUMINARY_DATABASE_HOST=<prod postgres host>   # defaults to LUMINARY_DATABASE_HOST
```

`LUMINARY_CREATE_DB_NAME`/`_USER`/`_PASSWORD` have no defaults — `db-create`
refuses to run without all three, same reasoning as
`LUMINARY_DATABASE_ADMIN_PASSWORD` having none. It's the Makefile wrapper
around directly invoking `db/create_db_and_user.sql`/`db/create_tables.sql`
(see their own header comments for the equivalent raw `psql` invocations).
Whatever name/user/password you pick must then go into the `database`/
`username`/`password` keys of the Secret named by `values.yaml`'s
`api.env.databaseCredentialsSecret` (see `deploy/create-secrets.sh`, which
prompts for all three) for the Helm deployment to actually connect with
them.

`deploy/db-rebuild-prod.sh` is the **destructive** sibling of `db-create`
above — a drop+recreate from scratch, for when you want to rebuild prod's
database rather than just provision it the first time. Lives alongside
`deploy/create-secrets.sh` rather than under `db/` since, like that
script, it's an interactive OpenShift-deployment-adjacent operational
tool rather than raw SQL meant to be run/read directly — it drives the
same files under `db/` (`../db/*.sql` relative to its own location) via
plain `psql` instead. Run it directly (no Makefile variables to export up
front):

```bash
deploy/db-rebuild-prod.sh
```

It prompts for the Postgres host/port/admin credentials and the target
database name/username/password, defaulting the name and username both to
`luminary-prod` (press enter to accept) — the same name used throughout
this section and in `deploy/create-secrets.sh`'s own defaults. It requires
typing the database name back as a confirmation before dropping anything,
then runs `drop_database.sql`/`drop_role.sql` followed by
`create_db_and_user.sql`/`create_extensions.sql`/`create_tables.sql`
against it — same three provisioning files `db-create` runs, just driven
directly instead of via Makefile variables. Update
`luminary-db-credentials` (`deploy/create-secrets.sh`) afterward if the
name/username/password changed from what's currently deployed.

`LUMINARY_DATABASE_ADMIN_USER`/`_PASSWORD` (default user `postgres`, no
default password) authenticate only for `db`/`db-recreate`/`db-drop`/
`db-create` — the running API never uses them, and neither does `db-update`, which connects
as the app role instead (it only ever alters objects inside a database
that role already owns, never roles/database ownership itself).
`db-update` also only touches `luminary-dev`/`luminary-unittest` — apply
`db/update.sql` to prod's own database by hand (see that file's own header
comment for the `psql` invocation), the same "separately, not by these
targets" split as provisioning. There's no migrations framework (see
`database.py`'s module docs): a schema change means updating
`database.py`'s `init_db()`, `db/create_tables.sql`, *and* `db/update.sql`
together — the first two so a brand-new database comes up fully current,
the third so an already-provisioned one can be patched up to match
without a full rebuild.

### Chat and search

The floating chat talks to any OpenAI-*compatible* chat endpoint, via the
`openai` Python SDK. `LUMINARY_OPENAI_BASE_URL` is never assumed to be
`api.openai.com` — point it at a self-hosted server (vLLM, Ollama, LM
Studio, etc.) if that's what you're running. With a photo open
(`POST /api/photos/{id}/chat`) the image is base64-encoded and attached to
the current message on every call, so the model can answer questions about
it; with none open (`POST /api/chat`) the chat is about the library as a
whole.

**The chat is also the app's search.** There is no search box: ask the
chat to find photos and the model picks one of eight search tools, passing
the search text itself.

| Tool                         | Finds photos by                                                                 |
|-------------------------------|----------------------------------------------------------------------------------|
| `search_photos_semantic`     | Meaning — photos whose description is similar to the query (see "Similarity search" below). Optional `match_level`: `loose` (the default, similarity ≥ 0.3), `moderate` (0.5), `strict` (0.7), `very_strict` (0.85) |
| `search_photos_by_text`      | Plain text match across everything known about a photo: file name and path, description, Florence-2 caption, location, names of people tagged in it, and tags (every word must appear somewhere). With `path_only`, just the file name and folder path |
| `search_photos_by_individual`| Person or pet — photos with a face tagged to the named individual, manually or automatically; an individual group's name means any of its members |
| `search_photos_by_tag`       | Tag — photos carrying the named tag |
| `search_photos_by_album`     | Album — the album's photos, computed at the time of the search like any album view |
| `search_photos_by_trip`      | Trip — the photos of a trip or day outing (dismissed trips are left out) |
| `search_photos_by_details`   | File type (`image`, `video`, `animated`), date range (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`, inclusive) and country/state/city; every detail given must match |
| `search_photos_by_repeated_individual` | Photos where one individual (optionally a named one) is tagged on 2+ faces in the same photo — usually a mis-tag; optional `min_faces` |

For the four named searches, a name matches exactly (ignoring case) if it
can, and otherwise by any name containing it — "alice" finds "Alice
Smith" unless someone is called just "Alice". Four more tools,
`list_individuals` (with person/pet and group), `list_tags`, `list_albums`
and `list_trips` (with dates), give the model every name with its photo
count, so it can answer "who's in my library?" or look up the right name
first; those only produce text, not gallery results.

**The search list.** Matches are kept out of the model's context, so a
model with a small context window isn't handed hundreds of file names. A
search puts its matches in a *search list* of `{id, filename, score}`
entries (score 0–1; a semantic match scores its similarity, any other
match 1), and the model is told only how many photos the list holds, its
highest, median and lowest score, and the names of the three best. Every
search tool takes a `mode`: `new` (the default) replaces the list,
`filter` keeps only the photos already in it that also match, `add`
merges the new matches in. Two further tools work on the list itself:

| Tool                   | Does                                                                              |
|------------------------|-----------------------------------------------------------------------------------|
| `search_list_stats`    | Reports the count and highest/median/lowest score; given a `score`, also how many photos are at or above it and how many below |
| `truncate_search_list` | Removes every photo scoring below `min_score`                                     |

The response's `search_results` carries the list, best score first (`[]`
if a first search matched nothing, `null` if the list wasn't changed).
The web UI closes any open photo and shows them in the gallery under the
sidebar's **Search Results** row, each tile with its match score as a
percentage in the bottom-right corner; that row brings the last search
back after browsing elsewhere. The UI sends the list back as the
request's `search_list` with each message, which is how a follow-up
("only the best ones", "just the ones with Alice") works on the previous
search. A search returns at most 500 photos.

**Object search.** While a photo is open the model has one more tool,
`locate_object`, for questions like "where's the dog?" or "is there a stop
sign?". It passes the phrase to search for; the API runs it through a local
[Florence-2](https://huggingface.co/microsoft/Florence-2-base)
vision-language model (`<CAPTION_TO_PHRASE_GROUNDING>`, in-process via
`torch`/`transformers`, loaded lazily on first use), hands the bounding
boxes found back to the chat model to word its answer, and returns them in
the response's `boxes` so the web UI can highlight them on the photo.
Florence-2 isn't a conversational model — it only locates a phrase — which
is why it's a tool of the chat model rather than something you pick. It's
only offered when `torch`/`transformers` are installed.

**The chat endpoint has to support tool calling** — e.g. vLLM needs
`--enable-auto-tool-choice` and a `--tool-call-parser` for the model. If
yours rejects requests that carry `tools`, set `LUMINARY_CHAT_TOOLS=false`:
chat still answers questions about the open photo, but there is then no
way to search.

**The response is a stream of events.** Both chat endpoints respond with
`application/x-ndjson`, one JSON object per line, sent as it happens:

- `{"tool": {"index", "name", "arguments", "status"}}` when the model calls
  a tool (`status: "running"`) and again when that call has finished
  (`"done"`, same `index`). The chat window shows each call as a line of
  its own — "Searching for photos of “beach”" — with a spinner until it
  finishes;
- `{"text": ...}` for the reply: in pieces as the model writes it with
  `LUMINARY_OPENAI_STREAMING` on, otherwise (the default) as one event once
  it is complete;
- `{"boxes": [...]}` when an object search found something, and
  `{"search_results": [...]}` when the search list changed.

A failure before the first event (not configured, the model endpoint
unreachable) is still an ordinary `503`/`502` JSON error; one after the
stream has started is reported in it, as a final `[chat backend failed]`
text event.

**Tracing.** Set `MLFLOW_TRACKING_URI` and every chat turn is recorded as
an [MLflow](https://mlflow.org/docs/latest/genai/tracing/) trace — the turn,
each call to the model (messages, reply, token counts when the server
reports them) and each tool call (arguments, result) — as is every
description rewrite ("Description enrichment" below). The open photo's
bytes are left out of the trace. Tracing can't break the app: if MLflow
can't be reached at startup an error is logged, the app runs untraced and
the connection is retried in the background (30s, doubling to 10 minutes);
if it goes away later, traces are dropped with a log line. These are
MLflow's own variables, read by MLflow itself:

| Variable                 | Default    | Purpose                                 |
|--------------------------|------------|-----------------------------------------|
| `MLFLOW_TRACKING_URI`    | *(none)*   | Tracking server URL; unset = no tracing (Helm: `api.env.mlflowTrackingUri`) |
| `MLFLOW_EXPERIMENT_NAME` | `luminary` | Experiment the traces are filed under (Helm: `api.env.mlflowExperimentName`) |
| `MLFLOW_WORKSPACE`       | *(none)*   | MLflow workspace, where the server has them (Helm: `api.env.mlflowWorkspace`) |
| `MLFLOW_TRACKING_AUTH`   | *(none)*   | `kubernetes-namespaced` to authenticate as the pod's service account (Helm: `api.env.mlflowTrackingAuth`; OpenShift AI also needs the RoleBinding `api.mlflowIntegration.serviceAccounts` creates) |
| `MLFLOW_TRACKING_TOKEN`  | *(none)*   | Bearer token, for running locally (e.g. `oc whoami --show-token`) |

| Variable                   | Default                     | Purpose                              |
|-----------------------------|------------------------------|---------------------------------------|
| `LUMINARY_OPENAI_API_KEY`  | *(none)*                    | Required                              |
| `LUMINARY_OPENAI_BASE_URL` | *(none — SDK default)*      | OpenAI-compatible endpoint URL        |
| `LUMINARY_OPENAI_MODEL`    | *(none)*                    | Required — the model name as your server calls it |
| `LUMINARY_OPENAI_STREAMING`| `false`                     | Send the reply text token-by-token instead of all at once (tool calls are reported live either way) |
| `LUMINARY_CHAT_TOOLS`      | `true`                      | Offer the chat model its tools (photo search, object search); set `false` if the endpoint doesn't support tool calling (Helm: `api.env.chatTools`) |
| `LUMINARY_OPENAI_VERIFY_SSL`| `true`                     | Validate the endpoint's TLS certificate; set `false` only for a trusted self-signed/internal-CA endpoint (Helm: `api.env.openaiVerifySsl`) |
| `LUMINARY_FLORENCE_MODEL`  | `microsoft/Florence-2-base` | Any Florence-2 checkpoint (object search, and captions at index time) |
| `LUMINARY_FLORENCE_DEVICE` | `cpu`                       | `cpu` or `cuda`                       |

Chat that's missing required config returns `503` with a message
naming the missing variable, rather than a generic failure.

In Kubernetes, `LUMINARY_OPENAI_API_KEY` is sourced from a `Secret` via the
Helm chart's `api.env.openaiApiKeySecret` (key `apiKey`), same pattern as
the photos-backend credentials above — never put it directly in
`values.yaml`.

Enabling the Florence-2 backend substantially increases the `api` pod's
memory footprint and image size (`torch`/`transformers`/`timm`/`einops`,
plus the downloaded model weights) — bump `api.resources` accordingly if you
turn it on. The `api` image installs the CPU-only `torch`/`torchvision`
wheels; for `cuda`, build it with
`--build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/<cuNNN>`.

### Confirming automatic tags

On the Faces page, expand a person or pet. Their faces are split into **To
review** (tagged automatically, lowest match score first) and **Confirmed**
(tagged or confirmed by hand). Confirm a correct match with its ✓, or select
several (checkboxes, Cmd/Ctrl-click, Shift-click for a range, or **Select all
to review**) and press **Confirm selected**. You can also drag a face, or the
selection, onto **Confirmed**. × removes a wrong tag.

A confirmed tag is the same as one you made by hand, including as a reference
for later matching, so confirm only what is right: there is no un-confirm (you
can still remove the tag). Confirming never changes a tag that is already
manual.

### How faces are matched

The worker finds each face's landmarks in the **original** photo, aligns it,
and compares it (ArcFace) with the average of the faces you tagged by hand for
each person. A face whose landmarks can't be found stays blank. Removing an
automatic tag stops that name for that face in that photo only. Pets are
matched separately (DINOv2).

The face models are InsightFace's `buffalo_l` (`det_10g`, `w600k_r50`),
downloaded into the worker image at build time. **Their licence allows
non-commercial research use only**
([InsightFace](https://github.com/deepinsight/insightface#license)).

The first `faces` run after upgrading reads the originals of every tagged,
untagged and rejected face once; later runs use the stored embeddings.
Existing tags are never changed. `bin/luminary-worker.sh recheck` lists the
automatic tags the new matching disagrees with.

### Measuring face matching

`make eval-faces` (`api/eval_faces.py`) measures automatic matching (people
only) against the faces tagged by hand, so a change to the matcher can be
compared with what runs now. It writes nothing to the database or the photo
library: the session is read-only and the script refuses to run otherwise.

```bash
# A restored backup is the safest copy to run on (bin/restore-db.sh).
# onnxruntime has no Python 3.15 build yet, so use a 3.13 venv.
uv venv -p 3.13 target/venv-eval
uv pip install -p target/venv-eval/bin/python -r api/requirements-dev.txt

make eval-faces VENV_DIR=target/venv-eval LUMINARY_DATABASE_HOST=localhost LUMINARY_DATABASE_NAME=luminary-restored \
  LUMINARY_PHOTOS_URI=smb://server/share/photos \
  ARGS="--birthdates target/birthdates.json --pose"
```

- `LUMINARY_DATABASE_USER`/`_PASSWORD` and `LUMINARY_PHOTOS_USERNAME`/`_PASSWORD`
  work as elsewhere. Add `LUMINARY_USE_MODEL_CACHE=0` if you haven't run
  `make install-models`. Use the same face thresholds as the worker. `make install-models` puts the
  face models where it looks; otherwise set `LUMINARY_FACE_MODEL_DIR`.
- Faces are aligned from their originals, so `LUMINARY_PHOTOS_URI` is required
  (read only). Embeddings are cached under `target/`.
- Options: `--birthdates file.json` (`{"name": "YYYY-MM-DD"}`, for results by
  age; keep it out of git), `--pose` (by face angle, a rough estimate from
  MTCNN's landmarks), `--sample N` (untagged faces to try, default 200, 0 for
  none), `--compare old/results.json`, `--seed`.

Output is `summary.md`, `results.json` and `sample.html` in
`target/eval-results/faces/<timestamp>/`. **They show family names and faces:
never commit, upload or publish them.** `sample.html` lists the untagged faces
the matcher would name, to judge by eye. `audit.html` lists rejections (auto
tags you removed) that closely match (0.5 or more) a face you tagged by hand as
the same person, so you can spot mistaken ones; nothing is changed.

The summary's "Rejection rules" table compares the ways a rejection can rule a
person out, over match thresholds 0.4-0.8 and reject thresholds 0.6/0.7/0.8.
The same-box rule can't show there: a held-out face shares no photo with its
rejections.

How to read it: tagged faces are split into 5 folds by photo day and each is
matched against references from the other folds. Faces whose person has no
reference there are reported on their own. "Simulated stranger" removes one
person's references and rejections and counts how often their faces still get
a name. Confirmed auto tags count as manual; unconfirmed ones are never used.

### Face detection

The worker's `sync` detects faces in each indexed photo via facenet-pytorch's
MTCNN (see `face_detection.py`'s module docstring) — a separate step from
the manual/automatic face *tagging* covered elsewhere in this README. Two
tunables:

| Variable                          | Default | Purpose                              |
|------------------------------------|---------|---------------------------------------|
| `LUMINARY_FACE_DETECTION_THRESHOLD`| `0.8`   | Confidence MTCNN must clear to report a detected face — lower catches more faces (partial/angled/small, or in a crowded photo) at the cost of more false positives; no single right value across different libraries, tune against your own |
| `LUMINARY_PET_DETECTION`           | `1`     | Also detect cats and dogs while indexing (`pet_detection.py`, a COCO Faster R-CNN) so they can be tagged like people. `0` skips the extra model pass entirely; human face detection never depends on it |
| `LUMINARY_PET_DETECTION_THRESHOLD` | `0.6`   | Minimum detector score for a cat/dog box — lower finds more partly-hidden animals at the cost of false positives; no verified-correct value, tune against your own library |
| `LUMINARY_FACE_MIN_SIZE`           | `150`   | Smallest face, in pixels of MTCNN's internally-resized copy of the image (not the original photo's resolution), it will report — lower catches smaller/more distant faces at the cost of more false positives and slower detection; facenet-pytorch's own MTCNN default (`20`) was confirmed too permissive in practice (spurious small-box detections) |
| `LUMINARY_PET_EMBEDDING_MODEL`     | `facebook/dinov2-small` | Image-embedding model that tells one pet from another (DINOv2 via `transformers`, ~90 MB; must be in the container's model cache) |
| `LUMINARY_PET_MATCH_THRESHOLD`     | `0.8`   | Cosine similarity at or above which a pet box is auto-tagged as a pet you tagged by hand. A different scale from the face one — DINOv2 scores run high (two unrelated test images already scored 0.79), so it starts strict; a too-loose value writes wrong tags, a too-strict one only matches nothing, and the log names the closest unmatched score to tune from. Not a verified value |
| `LUMINARY_PET_REJECT_THRESHOLD`    | `0.92`  | Pet counterpart of the face reject threshold below: similarity to a pet box you unmatched at or above which it won't be tagged as that pet again |
| `LUMINARY_ARCFACE_MATCH_THRESHOLD` | `0.37`  | Cosine similarity at or above which a face is auto-tagged as someone you tagged by hand. Measured with `make eval-faces`; higher gives more blanks and fewer wrong names (`0.40` roughly halves the strangers named). Replaces `LUMINARY_FACE_MATCH_THRESHOLD`, which is no longer read: it was for the earlier model's scale |
| `LUMINARY_FACE_MODEL_DIR`          | `$TORCH_HOME/insightface` | Where the face recognition model files are (`download_models.py` puts them there) |

For local testing, just set them in your shell before running `make
run-api` or `make test-api` (`config.py` reads both lazily, same as every
other `LUMINARY_*` setting, so neither is hardcoded into either Makefile
target):

```bash
LUMINARY_FACE_DETECTION_THRESHOLD=0.5 LUMINARY_FACE_MIN_SIZE=40 make run-api
```

For a deployed cluster, they're `api.env.faceDetectionThreshold`/
`api.env.faceMinSize` in the Helm chart's `values.yaml` (see
`deploy/helm/luminary/values.yaml`) — either edit them there or pass
`--set api.env.faceDetectionThreshold=0.5 --set api.env.faceMinSize=40` to
`helm upgrade`.

### Background job concurrency

`sync.py`'s indexing (face detection included) and `recognition.py`'s
"Refresh Faces" each fan files/photos out across a `ThreadPoolExecutor`
rather than processing one at a time — how many at once is
`LUMINARY_MAX_CONCURRENCY` (default `8`, the original hardcoded value for
both — see `config.get_max_concurrency()`'s docstring). Unlike the
settings above, it's read once at process start, not re-read per sync/
refresh run, since the executor's pool size can only be chosen once.

`make run-api` defaults it lower, to `4` (set in the Makefile, not
`config.py`, so it only affects local runs) — a laptop running `make
run-api` is typically sharing CPU with everything else you're doing,
unlike a dedicated k8s pod. Override with `make run-api
LUMINARY_MAX_CONCURRENCY=8`. For a deployed cluster it's
`api.env.maxConcurrency` in the Helm chart's `values.yaml`, defaulting to
`8` — edit it there or pass `--set api.env.maxConcurrency=4` to `helm
upgrade`.

### Reverse geocoding

Alongside the raw `latitude`/`longitude` decoded from a photo's EXIF GPS
tags, sync also stores a short, human-readable description of the same
coordinates in `photos.location_name` — e.g. `"Boone, North Carolina"`,
`"Grandfather Mountain State Park, Blowing Rock, North Carolina"`, or
`"Target, 123 North Point Pkwy, Alpharetta, Georgia"` if that exact spot
is mapped as a named business/street in OpenStreetMap — via
[OpenStreetMap's Nominatim](https://nominatim.org/) reverse-geocoding API
(free, no API key — the same OpenStreetMap service `PhotoMap.jsx` already
depends on for map tiles). This is best-effort: a lookup failure (network
error, timeout, or no GPS data on the photo at all) just leaves
`location_name` `null`, the same as a missing thumbnail or description —
it never fails a sync.

| Variable                    | Default                                     | Purpose                              |
|-------------------------------|------------------------------------------------|-----------------------------------------|
| `LUMINARY_GEOCODE_BASE_URL`  | `https://nominatim.openstreetmap.org/reverse` | Nominatim-compatible reverse-geocoding endpoint |
| `LUMINARY_GEOCODE_USER_AGENT`| `luminary-photo-browser/1.0`                | Sent as the `User-Agent` header — [Nominatim's usage policy](https://operations.osmfoundation.org/policies/nominatim/) requires one identifying the calling application |
| `LUMINARY_GEOCODE_ZOOM`      | `18`                                         | Which OSM feature layer the lookup resolves to (low = broad administrative area, high up to `18` = individual building/named business) — no single right value across very different photo subjects; tune against your own library |

The public Nominatim instance's usage policy caps requests at **one per
second**; `geocode.py` enforces that globally across sync's concurrent
worker threads, so it becomes the long pole of a sync for a GPS-heavy
library. Point `LUMINARY_GEOCODE_BASE_URL` at a self-hosted Nominatim
instance to remove that cap (or avoid depending on the public instance at
all, e.g. for an airgapped deployment).

Like `latitude`/`longitude` themselves, `location_name` is only
(re)computed when a photo is newly indexed or its file content changes
during sync — there's no automatic backfill for photos already indexed
before a geocoding-related setting (`LUMINARY_GEOCODE_ZOOM`, or the set of
address fields `geocode.py` looks at) changed. The worker's
`locations` step looks up only photos that have no location yet;
`bin/luminary-worker.sh locations --rescan` re-geocodes every photo with GPS
coordinates, picking up that new result — subject to the
same one-request-per-second cap against the public Nominatim instance above.

### Albums

An album is a named, **dynamic** view of the library, shown under **By Album** in
the sidebar. Its contents are never stored: they are computed each time it is
opened (`GET /api/albums/{id}/photos`), so a photo tagged tomorrow appears
without anyone touching the album. An album can optionally **inherit the rules of
a parent album** (tags, individuals and dates; chains are allowed). Where the two
disagree about the same tag, person or date, the child's rule wins. Hand-picked
photos are not inherited, and a parent can't be deleted while albums inherit from
it. See `docs/database-schema.md`. An album is the union of:

- photos added by hand (right-click one or a selection → **Add to album…**, or
  type a name there to create a new album with them),
- photos with any (or all) of a set of **tags**,
- photos containing any (or all) of a set of **individuals**.

An optional **date range** (inclusive at both ends, either end may be left open)
then restricts everything, including hand-picked photos; undated photos never
match a range. Tags and individuals can also be **excluded**: their photos are kept
out whatever else put them there, except that an included tag wins over an exclusion
(as do included individuals when the album's individual match is "any included
individual, even if excluded"; a child album's exclusion still beats what it only inherits), and an album with only exclusions (or only a date
range) starts from the whole library. Edit tag and individual rules on the **Albums**
page (expand an album) or, along with the dates, from the header above an open album. Hand-picked photos are removed on the
**Albums** page (the album button in the header, next to Faces): expand an album and
click the × on a photo. There is deliberately no remove item in the gallery's
right-click menu. Photos that are in an album because of a tag, individual or date
change by editing those rules. Editors and admins can manage albums; guests can
browse them. Albums only exist in Postgres:
deleting one never touches a photo or the photos backend.

API: `GET`/`POST /api/albums`, `GET`/`PATCH`/`DELETE /api/albums/{id}`,
`GET /api/albums/{id}/photos`, `GET /api/albums/{id}/manual-photos` (hand-added only),
`POST /api/albums/{id}/photos/add` and `/remove`.

**Internal albums.** An album that only exists to feed a tablet or other display can be
marked *internal* (Albums page → **Make internal**). It is left out of the sidebar and
the iPhone app, stays on the Albums page, can't be the default album, and its display
links work as before. `GET /api/albums` omits it unless `include_internal=true`.

**Remote displays.** For the phone/tablet slideshow apps, each album has a *slideshow
interval* (minutes each image is shown, default 15; set on the **Albums** page by
editors and admins) and, for admins, **remote-access tokens** (Albums page → expand an
album → *Remote access* → *Add token*; a random token is filled in and can be edited).
A display calls

```
GET /api/remote/album/image            Authorization: Bearer <token>
    [?exclude=<photo id>] [&max_width=<pixels>] [&max_height=<pixels>] [&max_dimension=<pixels>]
```

and receives one random still image (videos and animated images are skipped), always as a
JPEG to save bandwidth (transparent areas become black), scaled down (never up, aspect ratio kept) to fit any of the optional `max_width`,
`max_height` and `max_dimension` (longest side) limits, each 64-8192, with `X-Luminary-Display-Seconds` (how long to show it before asking again) and
`X-Luminary-Photo-Id` (pass it back as `exclude` to avoid a repeat). An album with no
images answers `204` with the same interval header. `401` = bad token, `429` = too many
bad tokens. Read-only: nothing is written to the photos backend.

**Full-screen display page.** Each token row also has *Open display* (a new tab) and
*Copy link*, which give `https://<your-host>/display#token=<token>`: the album as a
full-screen slideshow in any browser (click or press `F` for full screen; Space/→ for the
next image). Every album has a **default token**, created with the album, that can be
*regenerated* but not deleted. The token sits in the URL *fragment* rather than the query
string so that it is never sent to a server, and so never lands in access logs or
`Referer` headers. The link is still a credential: anyone who has it can see that album
until you regenerate or delete the token, so share it only where you would share the photos.

### Trips

The sidebar's **By Trip** section groups photos into trips: runs of photos
taken away from home. Only photos with **both a date and GPS coordinates**
take part — without either there's nothing to place on a timeline or a map,
so such a photo is never put in a trip automatically. Everything is derived
from data already in Postgres; the photos backend is never touched.

How it decides (`trip_detection.py`, pure and unit-tested; `trips.py` stores
the result):

1. **Home** is worked out from where the most distinct days are spent in each
   calendar year, so a move gives two dated homes. If you've entered or
   confirmed a home, that wins outright.
2. A photo farther than `LUMINARY_TRIP_HOME_RADIUS_KM` from the home in force
   on its date is *away*.
3. Away photos form a trip until more than `LUMINARY_TRIP_GAP_DAYS` pass with
   none, or a whole day is spent at home.
4. Candidates under `LUMINARY_TRIP_MIN_PHOTOS` photos or `LUMINARY_TRIP_MIN_HOURS`
   hours are dropped. One calendar day is a **day outing** (hidden in the
   sidebar until "Show day outings" is ticked); two or more are a **trip**.

Selecting a trip shows its photos in date order, grouped by day, under a map:
one numbered marker per stop (photos within `LUMINARY_TRIP_STOP_RADIUS_KM` of
each other), a dashed line in the order they were visited, and a home marker.
Click a stop to narrow the gallery to it. Times are treated as the wall clock
where the photo was taken — no time zone is worked out, since every threshold
is in days.

**Editing.** Detection is a starting point; what you change is kept. In a
trip's header: **Rename** (or go back to the generated name), **Merge with…**
another trip (the earlier one keeps its place), **Split…** at a date, and
**Dismiss** (hidden, and never detected again until restored from the Manage
page). In the gallery, right-click photos to **Add to trip…** (any photo, with
or without a date or GPS; it moves them out of another trip), and inside a trip
**Remove from this trip** (detection won't put them back) or **Use as the
trip's cover**. The Manage page's **Trips** section also makes a trip from a
date range. A rebuild only ever adds new trips and extends existing ones with
photos that are in no trip: it never moves a photo between trips, merges,
splits, or brings back what you dismissed.

**Home.** The Manage page shows the detected home(s) with an "Is this home?"
prompt until confirmed. Confirm it, edit it (coordinates, radius, and the dates
you lived there — add a second one when you move), or enter your own; once
you have, only those are used. Removing the last one lets detection take over
again. Changing a home rebuilds trips.

Trips are rebuilt after every sync and `locations` run, by the worker's own
`trips` step, and immediately (in the request) when a home changes. Names use
the place names from geocoding, so they get better after a `locations` run.

| Variable                          | Default | Purpose                                                                 |
|-----------------------------------|---------|-------------------------------------------------------------------------|
| `LUMINARY_TRIP_HOME_RADIUS_KM`    | `50`    | Distance from home beyond which a photo counts as away                  |
| `LUMINARY_TRIP_GAP_DAYS`          | `2`     | Days with no away photo that end a trip                                 |
| `LUMINARY_TRIP_MIN_PHOTOS`        | `10`    | Fewest photos for a trip/outing                                         |
| `LUMINARY_TRIP_MIN_HOURS`         | `4`     | Shortest span (first to last photo)                                     |
| `LUMINARY_TRIP_HOME_MIN_DAYS`     | `30`    | Distinct days in a year a place needs to be detected as home            |
| `LUMINARY_TRIP_STOP_RADIUS_KM`    | `2`     | Photos this close together are one stop on the map                      |

Like the face-match threshold, none of these has a verified-correct value;
tune them against your own library.

### Pets

Cats and dogs are detected while indexing (`pet_detection.py`; turn it off
with `LUMINARY_PET_DETECTION=0`) and tagged like people — add a *pet* in the
photo viewer or on the Manage page, then right-click a cyan box. Photos
indexed before this existed aren't re-scanned by sync; the worker's `pets` step
backfills them. It only
adds pet boxes — people and their tags are never touched — and re-running it
does nothing for photos it has already scanned.

Once you've tagged a pet by hand, the same post-sync matching that handles
people (and the Manage page's face refresh) auto-tags other boxes of that
pet, marked "auto" like people, and unmatching one is remembered the same
way. Pets are matched with their own model (DINOv2) and their own
thresholds (`LUMINARY_PET_MATCH_THRESHOLD`), never against people. If the
pet model can't load, pets are skipped and people are still matched.

### Movies

Movie files (`.mp4 .m4v .mov .webm .mkv .avi`) in the library are indexed like
photos and shown in the gallery with their poster frame, a video-camera icon
and their length; animated GIF/WebP/PNG get the icon too. Clicking one plays
it in the viewer with the browser's own player — originals are streamed as-is
(with HTTP `Range` support so seeking works) and never transcoded, so a file
plays only if your browser can decode it (H.264 `.mp4`/`.mov` everywhere; the
viewer offers a download link when it can't). The poster, date, GPS and
duration are read with `ffmpeg`/`ffprobe` (in the container image); movies are
not captioned or scanned for faces/pets. Read-only like everything else.
The `.mov` half of an iPhone Live Photo is skipped. See
`docs/video-support.md`.

| Variable | Default | Meaning |
|---|---|---|
| `LUMINARY_INDEX_VIDEOS` | `1` | `0` indexes images only |
| `LUMINARY_INDEX_LIVE_PHOTO_VIDEOS` | `0` | `1` also indexes Live Photo `.mov` clips |
| `LUMINARY_VIDEO_MAX_PROBE_BYTES` | `2147483648` | Larger movies on a non-local backend are indexed without a poster (they'd have to be copied to a temp file first) |
| `LUMINARY_VIDEO_CONCURRENCY` | `2` | Movies probed at once |

### Description enrichment

The description shown in the UI (`photos.description`) isn't Florence-2's
raw caption — that's stored separately, in `photos.vlm_description`, and
never shown directly. Instead, `enrich.py` has a general-purpose LLM (any
OpenAI-*compatible* chat endpoint — the **same** `LUMINARY_OPENAI_*`
config the "openai" photo chat backend above uses, so no separate setup is
needed if that's already configured) rewrite whichever facts are on hand
for a photo — its `vlm_description`, the names of any individuals tagged
in it, its `location_name`, and its filename — into one short,
natural-language description.

It is recomputed when a sync (re)generates `vlm_description`, when
"Refresh Faces" auto-matches a face, and by the worker's daily
`descriptions` step. Manual tagging does **not** recompute it: the LLM call
and embeddings are too heavy to run in the API during a tagging session, so
a new name appears after the next worker run. Removing a name (untag,
re-tag to someone else, deleting an individual) clears the description at
once, and it stays empty until that run. Each call is best-effort: if the
openai backend isn't configured, or a call fails, `description` is left as
it was.

No separate configuration beyond `LUMINARY_OPENAI_API_KEY`/`_MODEL`/
`_BASE_URL` (see "Photo chat" above) — if those aren't set, description
enrichment just never runs, the same as the openai chat backend itself.

The worker's `descriptions` step catches up whatever the calls above didn't:
it rewrites only descriptions that are missing (including failed calls) or whose
facts (filename, caption, location, tagged people and pets) changed since they
were written. After changing `enrich.py`'s prompt or the model, run
`bin/luminary-worker.sh descriptions --rescan` to rewrite every one.

### Similarity search (description embeddings)

`GET /api/photos/{id}/similar` finds other photos whose `description`
*reads* most like this one's, via per-sentence embeddings in the
`photo_embeddings` table and pgvector's cosine-distance operator — unrelated to "Refresh Faces" above,
which matches *faces* by image embedding, not photos by description text.

The chat's `search_photos_semantic` tool (see "Chat and search" above) is
the free-text equivalent: it embeds the query text with the same model as
the stored sentence embeddings, so the two are comparable, and returns the
photos at least as similar as its match level, most-similar first
(`storage.search_photos`). `GET /api/photos/search?q=...&threshold=...`
exposes the same search over plain HTTP; the web UI no longer calls it.

`embeddings.py` embeds with a **local** Hugging Face sentence-embedding
model (`LUMINARY_EMBEDDING_MODEL`, default `BAAI/bge-large-en-v1.5`), run
in-process via `sentence-transformers` — deliberately *not* a call to an
OpenAI-compatible embeddings endpoint. `LUMINARY_OPENAI_*` is for *chat
completions* only (see "Description enrichment" above); a self-hosted
OpenAI-compatible server may expose no embeddings endpoint at all, or one
backed by a different, incompatible model than whatever already generated
the embeddings stored in this database — running the model ourselves
removes that dependency entirely. At 1,024 native dimensions, the column
is declared `vector(1024)` (pgvector's plain type, whose HNSW/IVFFlat
index cap is 2,000 dimensions — no need for `halfvec`'s precision
tradeoff at this size, unlike the previous OpenAI `text-embedding-3-large`
choice). See `embeddings.py`'s module docstring for the full reasoning,
including what to do if you swap in a different embedding model.

A photo's `photo_embeddings` rows (one per description sentence) are regenerated automatically alongside
`description` itself — same trigger list as "Description enrichment"
above (including the "Refresh Descriptions" button), no separate step.
Running "Refresh Descriptions" is also how an already-populated library
picks up a newly-swapped-in `LUMINARY_EMBEDDING_MODEL` — it re-embeds
every photo's existing description text, no separate backfill job.
Best-effort, same semantics as every other derived field in this app: a
failure (missing torch/sentence-transformers, a Hugging Face cache miss)
just leaves it as whatever it already was.

**Reranking.** Semantic search is two-stage: the embedding search above
takes the best `LUMINARY_RERANK_CANDIDATES` photos (default 100) above a
loose floor, then `rerank.py` re-scores each against its whole description
with a local cross-encoder (`LUMINARY_RERANKER_MODEL`, default
`BAAI/bge-reranker-base`; `LUMINARY_RERANKER_DEVICE`). The match level then
applies to that score (0–1, a sigmoid of the model's logit). Set
`LUMINARY_RERANKER_MODEL=""` to turn it off; if the model isn't installed
or cached, search silently keeps the embedding order. The match levels were
chosen for cosine similarity, so tune them with `make eval-search
QUERIES=queries.json` (`api/eval_search.py`: precision/recall/MRR with and
without reranking, and a threshold sweep, over queries you've judged).

**Requires the `pgvector` Postgres extension** — see `db/
create_extensions.sql` and the "Database" section above. Without it,
`database.py`'s `init_db()` logs a warning once at startup and skips
`photo_embeddings.embedding`/its index; every other table/column still works
normally, and `GET /api/photos/{id}/similar` returns an empty list
instead of erroring.

## Local development

Requires Python 3.12+, Node 20+, `podman` (or `docker`), and a reachable
Postgres server (see "Database" above) on your `PATH`/network. Movie
indexing also needs `ffmpeg` (which includes `ffprobe`) on your `PATH`
(`brew install ffmpeg`); without it videos are still listed, just without a
poster or duration.

```bash
make install     # creates target/venv, installs web/node_modules, downloads the models into target/model-cache
make db          # provisions luminary-dev + luminary-unittest, role, and tables (first time only)
make test        # runs pytest (api) and vitest (web)
make run-api     # starts the API on http://localhost:8080 (reload)
make run-web     # starts the Vite dev server on http://localhost:5173
                 # (proxies /api to http://localhost:8080 by default)
```

All local `make` run/build artifacts — the Python venv and the pytest
cache — live under `target/` at the repo root. `make clean` removes it
(along with `web/node_modules` and `web/dist`, which stay in `web/` since
the container build expects them there). Photo metadata now lives in
Postgres rather than under `target/` — see "Database" above.

See `make help` for all targets.

## Building container images

```bash
make build                       # builds luminary-api and luminary-web images
make build IMAGE_REGISTRY=quay.io/myorg TAG=1.0.0
make push                        # pushes both images to IMAGE_REGISTRY
```

`CONTAINER_ENGINE` defaults to `podman`; override with `make build CONTAINER_ENGINE=docker`.

The web image is a multi-stage build: Node builds the static bundle, then an
unprivileged nginx image serves it and reverse-proxies `/api/*` to
`API_PROXY_TARGET` (set via an environment variable at container start,
templated into the nginx config with `envsubst`). This lets the same image
be pointed at any API service URL without rebuilding.

The api image's build also downloads and bakes in Florence-2
(`LUMINARY_FLORENCE_MODEL`, same Makefile variable `run-api` uses --
`make build-api LUMINARY_FLORENCE_MODEL=...` passes it through as a
`--build-arg`), the worker image the ArcFace face
recognition models, and the local embedding model behind similarity search
(`LUMINARY_EMBEDDING_MODEL`, same override story — see "Similarity
search" below), so none of the three is ever downloaded at container
startup or on a pod's first real chat/sync/"Refresh Faces"/search
request — `HF_HUB_OFFLINE=1` is set for the running container
specifically to make that a hard guarantee (a mismatched
`LUMINARY_FLORENCE_MODEL`/`LUMINARY_EMBEDDING_MODEL` at deploy time fails
loudly instead of silently fetching a different checkpoint). This does
mean `make build-api`/the Jenkinsfile's equivalent step need network
access to Hugging Face/GitHub during the build, and the resulting image
is correspondingly larger (all three sets of weights, not just the Python
dependencies) -- see `api/Containerfile`'s own comments for the full
reasoning.

Locally, `make install` (its `install-models` step, which runs the same
`api/download_models.py` the image build does) downloads those three sets
of weights into `target/model-cache`, and `make run-api` points
`HF_HOME`/`TORCH_HOME` there with `HF_HUB_OFFLINE=1` — the same setup as the
deployed pod. `make run-api LUMINARY_USE_MODEL_CACHE=0` opts out (tools use
their own defaults and may download). This only caches the *files*; the
model is still loaded into memory once per process on first use.

## Deploying to OpenShift

The Helm chart in `deploy/helm/luminary` deploys both components:

- a `Deployment` + `Service` + `Route` for the API, with a `PersistentVolumeClaim`
  for photo storage
- a `Deployment` + `Service` + `Route` for the web app, configured to proxy to
  the API's in-cluster Service

Before the first install, create the Secrets the chart expects for the
database, the photos backend, and the OpenAI-compatible chat endpoint
(`oc login` first):

```bash
deploy/create-secrets.sh
```

This prompts for the database username/password, the photos-backend
username/password, and the OpenAI API key, then creates
`luminary-db-credentials`, `luminary-photos-credentials`, and
`luminary-openai-credentials` in the `luminary` namespace — the exact names
`deploy/helm/luminary/values.yaml`'s `api.env.databaseCredentialsSecret` /
`api.env.photosCredentialsSecret` / `api.env.openaiApiKeySecret` already
point at. The database username/password must match whatever role
`make db` (see "Database" below) actually provisioned. Skip the photos
and/or OpenAI prompts' secrets only if your photos backend needs no
credentials (local/NFS, S3 via IAM role) and you're not using the `openai`
chat backend — the database secret is always required.

```bash
helm lint deploy/helm/luminary -f deploy/helm/luminary/values-ocp.yaml
helm template luminary deploy/helm/luminary -f deploy/helm/luminary/values-ocp.yaml
helm upgrade --install luminary deploy/helm/luminary \
  -f deploy/helm/luminary/values-ocp.yaml \
  --namespace luminary --create-namespace \
  --set image.repository=quay.io/myorg \
  --set image.tag=1.0.0
```

### Deploying to k3s (Traefik)

The same chart runs on k3s. There is no shared `values.yaml`: each platform
has one complete file, `values-ocp.yaml` (Routes, big resources, the KServe
chat endpoint; what ArgoCD uses) and `values-k3s.yaml` (an HTTPS `Ingress` (websecure + TLS secret `luminary-web-tls`)
for the web component on k3s's bundled Traefik, smaller resources; set
`web.ingress.host`). Only web is exposed; its nginx proxies `/api/*`, as
behind the Route.

```bash
deploy/create-secrets.sh        # uses oc, or kubectl when oc is absent
deploy/deploy-k3s.sh            # helm install/upgrade onto the "evolved" cluster
```

`deploy-k3s.sh` finds the kubeconfig in the home-utils repo (see its header),
signs in through SSO (`kubectl oidc-login`), and runs `helm upgrade --install`
with `values-k3s.yaml`; `IMAGE_TAG=<n>` overrides the image tag.

If the node cannot reach the registry (it is in the DMZ), run
`deploy/deploy-k3s.sh` (image loading is the default; `LOAD_IMAGES=0` skips it,
and the Jenkins build number is `global.image.tag` in `values-k3s.yaml`, or
`IMAGE_TAG=<n>`; images the node already has under that tag are not sent again,
`deploy/deploy-k3s.sh --force` removes and resends them
and restarts the pods): it first asks for
your Jenkins username and password, downloads that build's archived api and web
image tarballs (`deploy/load-images-k3s.sh`; defaults to
`http://build.home.glroland.com:8080`, job `luminary`, overridable with
`JENKINS_URL`/`JENKINS_JOB`), streams them to the node over SSH and imports them into
k3s, so the pods start from the node's own store. The worker image
(`luminary-worker`, run by `bin/luminary-worker.sh`) is loaded too, into the
podman store of the node's `cloudsync` user (`WORKER_USER` overrides; run the
worker as that user; with docker the store is shared and the user needs the
`docker` group) as `<repository>/luminary-worker:<n>` and
`:latest`, the script's default image, and `bin/luminary-worker.sh` is copied to
`/mnt/data/luminary-worker.sh` on the node (`DATA_DIR` overrides). It also asks once for the SSH
password (`NODE_SSH`, default `evolved`) and once for sudo's. No container
engine is needed locally. Jenkins keeps only the last 3 builds' artifacts, and
`IfNotPresent` never replaces an existing tag, so use the new build's number.

### GitOps via ArgoCD

`deploy/argo-app.yaml` defines an ArgoCD `Application` that tracks this
repository's `deploy/helm/luminary` path and syncs it into the `luminary`
namespace. Update `spec.source.repoURL` to point at your fork/remote, then:

```bash
oc apply -f deploy/argo-app.yaml
```

With `syncPolicy.automated` enabled, ArgoCD will keep the cluster in sync with
this repository and self-heal any drift.

## Testing

- **api**: `pytest` with FastAPI's `TestClient`, exercising sync/list/
  metadata/thumbnail/original/delete/chat flows against a temporary photos
  directory and the real `luminary-unittest` Postgres database (`make
  test-api` points `LUMINARY_DATABASE_*` at it — see "Database" above) —
  there's no per-test throwaway database; the test fixture empties
  its tables at the start of every test for isolation instead.
  `luminary-unittest` is separate from `luminary-dev` (what `make run-api`
  uses), so a test run never clears your locally-indexed dev photos. Chat
  tests mock the `openai` client and the
  `chat.ask`/`chat.locate_object` boundary rather than hitting a real
  endpoint or loading real model weights; the Florence-2 "torch/transformers
  not installed" error path is simulated by patching `__import__` rather
  than relying on them being absent from the environment (`make install`
  does pull them in).
- **web**: `vitest` + `@testing-library/react`, mocking the API client to
  test loading, empty, populated, and error states (`make test-web`).

## Known limitations

- Dev-only JS tooling (`vite`/`vitest`'s bundled `esbuild`) currently has a
  handful of advisories affecting the local dev server; none of it ships in
  the production nginx image, which only contains the built static assets.
  Run `npm audit` in `web/` periodically and upgrade when a non-breaking fix
  lands.
- Photo metadata now lives in Postgres, which multiple API replicas could
  share, and the API no longer runs sync or any other job, but
  `api.replicaCount > 1` still isn't fully supported: the duplicate search's
  progress and finished CSV are in-memory, per-replica state. Each connection is also a
  fresh, unpooled Postgres connection per call — fine at this project's
  scale, but a connection pool would be the first thing to add alongside
  multi-replica support.
- Florence-2 has been smoke-tested end-to-end against real
  `microsoft/Florence-2-base` weights on CPU (both the grounding and plain
  caption paths). Unit tests cover the documented boundary
  (`chat._load_florence`/`chat.locate_object`) with fakes, plus the
  "torch/transformers not installed" path simulated at the import boundary
  (not relied on as ambient environment state, since `make install` does
  pull them in from `requirements.txt`). Pin `transformers==4.49.0` exactly
  as in `requirements.txt` — Florence-2's `trust_remote_code=True` model
  code breaks against newer `transformers` releases (see `chat.py`'s
  comment on that pin).

## CI

`deploy/Jenkinsfile` is a Jenkins pipeline that checks out this repository,
builds the `luminary-api` and `luminary-web` container images from their
respective `Containerfile`s, archives each as a build artifact, then loads,
tags, and pushes both to `registry.home.glroland.com/luminary/`.
