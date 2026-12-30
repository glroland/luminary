#!/usr/bin/env bash
# Runs Luminary's worker container once and exits with its exit code, so a
# scheduler (cron, systemd timer, Jenkins, ...) can tell success from failure.
#
#   bin/luminary-worker.sh                    # the whole chain: backfill, sync,
#                                             #   locations, trips, pets, faces,
#                                             #   descriptions
#   bin/luminary-worker.sh sync               # one step
#   bin/luminary-worker.sh sync trips         # several, in the order given
#   bin/luminary-worker.sh faces --full       # destructive full face refresh
#   bin/luminary-worker.sh recheck            # preview the auto tags `faces` would change
#   bin/luminary-worker.sh pets --rescan
#   bin/luminary-worker.sh --keep-going       # run the rest after a failed step
#   bin/luminary-worker.sh --list             # steps and what they do
#
# Every argument is handed to the worker unchanged (see api/src/app/worker.py).
#
# Exit codes (the worker's, passed straight through):
#   0 ok   1 a step failed   2 bad arguments   3 done, but some files failed
#   75 another worker is already running   130/143 interrupted (SIGINT/SIGTERM)
#   125-127 the container engine itself failed (image missing, etc.)
#
# Configuration, all optional. Under cron nothing needs to be exported: put the
# settings in ~/luminary-worker.env. The LUMINARY_WORKER_IMAGE, _PULL, _ARGS,
# LUMINARY_PHOTOS_MOUNT and CONTAINER_ENGINE lines there configure this script
# too (values unquoted; a variable set in the environment wins).
#   LUMINARY_WORKER_IMAGE   image to run (default: registry.home.glroland.com/luminary/luminary-worker:latest)
#   CONTAINER_ENGINE        podman or docker (default: podman if installed, else docker)
#   LUMINARY_ENV_FILE       a KEY=value file handed to the container (--env-file),
#                           default ~/luminary-worker.env if that exists:
#                           LUMINARY_DATABASE_*, LUMINARY_PHOTOS_*, LUMINARY_OPENAI_*, ...
#   LUMINARY_PHOTOS_MOUNT   a host directory to mount READ-ONLY at /photos. Set
#                           LUMINARY_PHOTOS_URI=/photos with it (the default when
#                           this is set and LUMINARY_PHOTOS_URI is not). Leave
#                           unset for smb://, s3:// or https:// libraries.
#   LUMINARY_WORKER_PULL    --pull policy for the engine (default: missing)
#   LUMINARY_WORKER_ARGS    extra engine arguments, e.g. "--network host"
#
# Any LUMINARY_*, MLFLOW_*, AWS_* and HF_* variable already set in the calling
# environment is forwarded to the container too (by name, so values never show
# up in the process list).
set -uo pipefail

log() { printf '%s luminary-worker: %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" >&2; }

if [ -z "${LUMINARY_ENV_FILE:-}" ] && [ -f "${HOME:-}/luminary-worker.env" ]; then
  LUMINARY_ENV_FILE="$HOME/luminary-worker.env"
fi
if [ -n "${LUMINARY_ENV_FILE:-}" ]; then
  if [ ! -r "$LUMINARY_ENV_FILE" ]; then
    log "cannot read LUMINARY_ENV_FILE=$LUMINARY_ENV_FILE"
    exit 2
  fi
  # This script's own settings. Read line by line, never sourced: the file also
  # holds passwords, which the shell must not interpret.
  while IFS='=' read -r key value || [ -n "$key" ]; do
    case "$key" in
      LUMINARY_WORKER_IMAGE|LUMINARY_WORKER_PULL|LUMINARY_WORKER_ARGS|LUMINARY_PHOTOS_MOUNT|CONTAINER_ENGINE)
        [ -n "${!key:-}" ] || printf -v "$key" '%s' "$value" ;;
    esac
  done < "$LUMINARY_ENV_FILE"
fi

# cron gives no XDG_RUNTIME_DIR, which rootless podman wants (the directory
# exists once lingering is enabled: loginctl enable-linger <user>).
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
  XDG_RUNTIME_DIR="/run/user/$(id -u)"
  export XDG_RUNTIME_DIR
fi

image="${LUMINARY_WORKER_IMAGE:-registry.home.glroland.com/luminary/luminary-worker:latest}"
engine="${CONTAINER_ENGINE:-}"
if [ -z "$engine" ]; then
  if command -v podman >/dev/null 2>&1; then engine=podman; else engine=docker; fi
fi
if ! command -v "$engine" >/dev/null 2>&1; then
  echo "luminary-worker: container engine '$engine' not found" >&2
  exit 127
fi

args=(run --rm --pull "${LUMINARY_WORKER_PULL:-missing}" --name "luminary-worker-$$")

if [ -n "${LUMINARY_ENV_FILE:-}" ]; then
  args+=(--env-file "$LUMINARY_ENV_FILE")
fi

while IFS= read -r name; do
  args+=(-e "$name")
done < <(env | grep -E '^(LUMINARY|MLFLOW|AWS|HF)_[A-Za-z0-9_]*=' | cut -d= -f1)

if [ -n "${LUMINARY_PHOTOS_MOUNT:-}" ]; then
  if [ ! -d "$LUMINARY_PHOTOS_MOUNT" ]; then
    log "LUMINARY_PHOTOS_MOUNT=$LUMINARY_PHOTOS_MOUNT is not a directory"
    exit 2
  fi
  # Read-only on purpose: the worker, like the API, never writes to the library.
  args+=(-v "$LUMINARY_PHOTOS_MOUNT:/photos:ro")
  [ -z "${LUMINARY_PHOTOS_URI:-}" ] && args+=(-e LUMINARY_PHOTOS_URI=/photos)
fi

# shellcheck disable=SC2206  # intentional word splitting of extra engine args
[ -n "${LUMINARY_WORKER_ARGS:-}" ] && args+=(${LUMINARY_WORKER_ARGS})

log "starting: $engine run $image ${*:-(whole chain)}"
started=$SECONDS

"$engine" "${args[@]}" "$image" "$@" &
pid=$!

# Forward a stop request to the container (which stops its job cleanly), then
# keep waiting for it so the real exit code comes back.
trap 'log "signal received; asking the worker to stop"; kill -TERM "$pid" 2>/dev/null' TERM INT
wait "$pid"
rc=$?
if kill -0 "$pid" 2>/dev/null; then
  wait "$pid"
  rc=$?
fi
trap - TERM INT

log "finished with exit code $rc after $((SECONDS - started))s"
exit "$rc"
