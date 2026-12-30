# The Luminary worker

The worker runs every background job once and exits. The API runs none of them
(apart from the Manage page's duplicate search). The code is
`api/src/app/worker.py`, the image `api/Containerfile.worker`, and the launcher
`bin/luminary-worker.sh`.

It only reads the photos backend. It never writes to, creates in or deletes
from it.

## Quick reference

```bash
bin/luminary-worker.sh                  # daily run: the whole chain
bin/luminary-worker.sh sync             # one step
bin/luminary-worker.sh sync trips       # several, in the order given
bin/luminary-worker.sh --list           # steps and what they do

bin/luminary-worker.sh backfill locations descriptions --rescan   # redo it all (slow)
bin/luminary-worker.sh descriptions --rescan                      # rewrite every description
bin/luminary-worker.sh locations --rescan                         # re-geocode every photo
bin/luminary-worker.sh recheck                                    # preview auto tag changes
bin/luminary-worker.sh pets --rescan                              # DESTRUCTIVE to pet tags
bin/luminary-worker.sh faces --full                               # DESTRUCTIVE to all people's face tags
```

## Getting a new image

The script runs `registry.home.glroland.com/luminary/luminary-worker:latest`
unless told otherwise, and by default (`LUMINARY_WORKER_PULL=missing`) keeps
using the copy the machine already has.

Jenkins (`deploy/Jenkinsfile`) pushes images tagged with the **build number
only**. It does not move `:latest`. So pulling `:latest` after a Jenkins build
does not get you that build.

### A node that cannot reach the registry (the k3s node, `evolved`)

Do not pull there. From a checkout on your own machine, send the Jenkins build
to the node:

```bash
IMAGE_TAG=<build number> deploy/load-images-k3s.sh
```

This loads the image into the worker user's podman (or docker), tags it with
the build number and `:latest`, and copies `luminary-worker.sh` to the node.
It loads the API and web images for that build too. Without `IMAGE_TAG` it uses
the tag in `deploy/helm/luminary/values-k3s.yaml`. Add `--force` to send images
the node already has under that tag. See the script's header for its other
settings.

Then run the worker normally, without `LUMINARY_WORKER_PULL=always`.

### A machine that can reach the registry

Run a specific Jenkins build (the script pulls it because it is missing):

```bash
LUMINARY_WORKER_IMAGE=registry.home.glroland.com/luminary/luminary-worker:<build number> \
  bin/luminary-worker.sh
```

If `:latest` was pushed by hand (below), fetch it with:

```bash
LUMINARY_WORKER_PULL=always bin/luminary-worker.sh
# or just pull, without running anything:
podman pull registry.home.glroland.com/luminary/luminary-worker:latest
```

### Building by hand

```bash
make build-worker     # builds luminary-worker:latest
make push-worker      # pushes it to the registry
make build-worker push-worker TAG=<tag>
```

## How a run works

1. Arguments are checked. Bad ones exit `2` and nothing runs.
2. The worker takes a Postgres advisory lock. If another worker holds it, it
   exits `75`.
3. Steps run one after another. A failed step stops the chain unless
   `--keep-going` is given.
4. It logs a summary of each step's status and time, and exits.

**The rule: model work happens only for what changed.** A run with nothing new
makes no LLM calls.

The default chain is
`backfill → sync → locations → trips → pets → faces → descriptions`. The order
matters: each step can create work for a later one.

| Step | Picks up | Model work |
|---|---|---|
| `backfill` | Missing tables, columns and derived values; notes without an embedding | Text embedding, for those notes |
| `sync` | New, changed, removed and unfinished files | Caption, face and pet detection, LLM description |
| `locations` | Photos with GPS, no location, never looked up | LLM, only where the description's facts changed |
| `trips` | All dated, located photos | None |
| `pets` | Photos not yet scanned for pets | Pet detector |
| `faces` | Untagged faces | Face and pet embeddings; LLM for photos that gain a match |
| `descriptions` | Missing or out-of-date descriptions and embeddings | LLM and text embedding |

### `backfill`

Creates anything missing in the schema, fills columns added after your photos
were indexed, records what existing descriptions were built from (once, after
upgrading), and embeds notes that have no embedding.

### `sync`

Lists the backend, keeps images and videos, and compares each file with the
index by its path under the photos root.

| File | What happens |
|---|---|
| Not in the index | Inserted and processed in full |
| Size differs from the index | Everything derived from it is recomputed, **including face boxes, so its face tags are lost** |
| Same size, something missing (thumbnail, caption/faces, checksum, date) | Only the missing part is filled in |
| Same size, complete | Skipped without opening it |
| In the index, not on the backend | The row is deleted, along with its tags, notes and album and trip entries |

Change detection uses **size only**. An edit that leaves the size identical is
not noticed; see [Forcing work](#forcing-work).

For an image, processing is: thumbnail, date and GPS from EXIF, checksum,
reverse geocode, Florence-2 caption, face detection, pet detection, then the LLM
description. Videos get a poster thumbnail and metadata, but no caption, face or
pet detection.

A cancelled sync never deletes rows.

**Empty-library guard.** If sync finds no photos at all while the index has
some, it deletes nothing and fails (exit `1`): an unmounted share or a wrong
`LUMINARY_PHOTOS_URI` looks exactly like that. If you really did empty the
library, use **Purge** on the Manage page. The guard does not cover a partial
loss, such as one missing subfolder: those rows are still deleted.

### `locations`

Reverse-geocodes photos that have coordinates, no location name and have not
been looked up before. A photo with no address (open ocean) is remembered
(`photos.geocode_done`) so it is not asked about again. A failed request is
retried next run. Requests are limited to **one per second**.

### `trips`

Rebuilds trips from dates and locations. It never moves a photo between trips
or recreates a dismissed one. See the README's "Trips".

### `pets`

Scans photos not yet scanned for cats and dogs. With nothing to scan, no model
is loaded. A photo that cannot be read is retried next run.

### `faces`

Compares every untagged face with the people and pets you have tagged **by
hand**, and tags the matches. It never overwrites a tag. Embeddings of faces,
references and rejected faces are computed once and stored, so later runs only
compare numbers. Threshold changes take effect on the next normal run.

### `descriptions`

A description is rewritten when it is missing, or when any fact it was built
from has changed:

- filename
- Florence-2 caption
- location name
- names of tagged people and pets
- media kind

A fingerprint of those facts is stored in `photos.description_facts_hash`. The
prompt wording and the LLM model are **not** part of it, so changing either
rewrites nothing until you use `--rescan`.

A failed LLM call leaves the old text (or none) and is retried next run. A
description with no search embedding is embedded again without calling the LLM.

## Re-checking automatic face tags

Every `faces` run first re-judges the automatic tags, so your corrections reach
the ones already there, then matches untagged faces. It uses the same rule,
thresholds and rejections for both, for people and pets:

- Each automatic tag is kept, moved to someone else, or removed when nobody
  scores high enough.
- Manual tags are always considered right and are never touched. Picking the
  same name again on a correct automatic tag makes it manual.
- Removing or changing an automatic tag by hand records a rejection, so that
  face and ones like it aren't tagged as that individual again.
- A tag whose individual has no manually tagged face is left alone.

`bin/luminary-worker.sh recheck` lists what the next `faces` run would change
(lines starting `Re-check:`) and changes no tag or description. There is no
undo short of a database backup, so preview after changing a match threshold.
`faces --full` skips the re-check: it discards every tag anyway.

## Forcing work

### Whole steps

`--rescan` needs at least one of the steps it applies to named, so a plain run
never implies it. When several steps are named, it applies to each.

| Command | Redoes | Loses |
|---|---|---|
| `backfill --rescan` | Every note embedding | Nothing |
| `locations --rescan` | Every location lookup (at least one second per photo) | Nothing, though a location name may change |
| `descriptions --rescan` | Every description and its embedding | Previous description text |
| `pets --rescan` | Pet detection on every photo | **Pet tags** |
| `faces --full` | Face detection on every photo, then matching | **Every person's face tag, manual and automatic** (pet tags are kept) |

After `faces --full`, tag at least one face of each person by hand again before
anything can match.

`locations --rescan` rewrites descriptions only where the location changed. Add
`descriptions --rescan` to rewrite all of them.

`sync` and `trips` have no force option.

### Selected photos

There is no command for this. Change the database, then run the step. These
examples use one folder; take a backup first if in doubt.

Rewrite descriptions, keeping the old text until the new one arrives:

```sql
UPDATE photos SET description_facts_hash = 'stale' WHERE filename LIKE '2024 Lake Tahoe/%';
-- then: bin/luminary-worker.sh descriptions
```

Setting the column to `NULL` does **not** work: the worker treats that as a
description from before fingerprints existed and marks it current.

Look up locations again:

```sql
UPDATE photos SET location_name = NULL, geocode_done = FALSE WHERE filename LIKE '2024 Lake Tahoe/%';
-- then: bin/luminary-worker.sh locations
```

Regenerate thumbnails:

```sql
UPDATE photos SET thumbnail = NULL, phash_done = FALSE WHERE filename LIKE '2024 Lake Tahoe/%';
-- then: bin/luminary-worker.sh sync backfill
```

Redo the caption and face detection. **This removes those photos' face and pet
tags:**

```sql
UPDATE photos SET face_detection_done = FALSE WHERE filename LIKE '2024 Lake Tahoe/%';
-- then: bin/luminary-worker.sh sync
```

Reprocess a file from scratch, for example one edited without changing size.
**This also removes its face and pet tags:**

```sql
UPDATE photos SET size_bytes = -1 WHERE filename = '2024 Lake Tahoe/IMG_1760.jpeg';
-- then: bin/luminary-worker.sh sync
```

Re-embed all descriptions without calling the LLM, for example after changing
the embedding model:

```sql
DELETE FROM photo_embeddings WHERE source_type = 'D';
-- then: bin/luminary-worker.sh descriptions   (and backfill --rescan for notes)
```

## Progress, stopping and exit codes

`sync`, `locations`, `pets` and `descriptions` log how many photos they have to
process before starting. Progress lines appear every 30 seconds and, except for
`sync`, estimate the time left. `faces` cannot predict its LLM calls, since they
depend on what matches.

Ctrl-C (or `SIGTERM`) stops at the next checkpoint. Finished work is kept, and
the next run picks up the rest. A cancelled `--rescan` or `--full` does not
resume where it stopped: a normal run will not redo the remaining photos.

| Exit | Meaning |
|---|---|
| 0 | Everything ran and completed |
| 1 | A step failed; the log names it |
| 2 | Bad arguments |
| 3 | Everything ran, but some files could not be processed |
| 75 | Another worker is running; nothing was done |
| 130 / 143 | Stopped by SIGINT / SIGTERM |
| 125–127 | The container engine failed (image missing, etc.) |

## Configuration

The script reads `~/luminary-worker.env` (or `LUMINARY_ENV_FILE`) and forwards
`LUMINARY_*`, `MLFLOW_*`, `AWS_*` and `HF_*` variables to the container.

Script settings:

| Variable | Default | Purpose |
|---|---|---|
| `LUMINARY_WORKER_IMAGE` | `…/luminary-worker:latest` | Image to run |
| `LUMINARY_WORKER_PULL` | `missing` | The engine's `--pull` policy |
| `CONTAINER_ENGINE` | `podman`, else `docker` | |
| `LUMINARY_PHOTOS_MOUNT` | unset | Host directory mounted read-only at `/photos` |
| `LUMINARY_WORKER_ARGS` | unset | Extra engine arguments, e.g. `--network host` |

Worker settings (the README lists the rest):

| Variable | Default | Purpose |
|---|---|---|
| `LUMINARY_DATABASE_HOST`, `_PORT`, `_NAME`, `_USER`, `_PASSWORD` | | Postgres |
| `LUMINARY_PHOTOS_URI`, `_USERNAME`, `_PASSWORD` | `/data/photos` | Photo library |
| `LUMINARY_OPENAI_BASE_URL`, `_MODEL`, `_API_KEY` | | LLM; without a model and key, no descriptions are written |
| `LUMINARY_MAX_CONCURRENCY` | `8` | Parallel work in `sync` and `faces` |
| `LUMINARY_WORKER_PROGRESS_SECONDS` | `30` | Progress interval; `0` turns it off |
| `LUMINARY_GEOCODE_BASE_URL`, `_ZOOM` | public Nominatim, `18` | Reverse geocoding |
| `LUMINARY_FACE_MATCH_THRESHOLD`, `LUMINARY_PET_MATCH_THRESHOLD` | `0.4`, `0.8` | Automatic tagging |
| `LUMINARY_LOG_LEVEL` | `INFO` | |

## Scheduling

The script's path is enough for cron when the settings are in
`~/luminary-worker.env`:

```cron
0 2 * * * /mnt/data/luminary-worker.sh >> /var/log/luminary-worker.log 2>&1
```

Make sure the cron user can write the log file. Rootless podman also needs
lingering enabled for that user (`loginctl enable-linger <user>`).

## Running without a container

```bash
make run-worker                       # whole chain against the dev database
make run-worker ARGS="sync trips"
```
