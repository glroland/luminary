#!/usr/bin/env bash
#
# Back up a Postgres database, including the photo thumbnails (BYTEA) stored in it.
#
# Usage: bin/backup-db.sh [-z] [-p port] <hostname> <database> <output-dir>
#   e.g. bin/backup-db.sh -z db.home.glroland.com luminary ~/backups
#
# Connects to <hostname> as the "postgres" admin user and prompts for its
# password (or set PGPASSWORD to skip the prompt). The dump is written with
# pg_dump's directory format, which is a folder of several files (a table of
# contents plus one compressed data file per table), into
#   <output-dir>/<database>-<YYYYmmdd-HHMMSS>/
# With -z that folder is zipped into a single <database>-<timestamp>.zip and the
# folder is removed. -p sets the port (default 5432).
#
# Read-only against the database. Requires pg_dump (and zip, with -z).
# Restore with: pg_restore -h <host> -U postgres -d <database> <folder>
#
# Exit codes: 0 done, 1 failed, 2 bad usage.

set -uo pipefail

usage() { sed -n '2,19p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

ZIP=0
PORT=5432
while getopts "zp:h" opt; do
    case "$opt" in
        z) ZIP=1 ;;
        p) PORT="$OPTARG" ;;
        h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
shift $((OPTIND - 1))

if [ $# -ne 3 ]; then usage >&2; exit 2; fi
HOST="$1"; DB="$2"; OUTDIR="$3"

command -v pg_dump >/dev/null || { echo "error: pg_dump not found" >&2; exit 1; }
if [ "$ZIP" -eq 1 ]; then
    command -v zip >/dev/null || { echo "error: zip not found" >&2; exit 1; }
fi

if [ -z "${PGPASSWORD:-}" ]; then
    read -r -s -p "Password for postgres@${HOST}: " PGPASSWORD
    echo
    [ -n "$PGPASSWORD" ] || { echo "error: empty password" >&2; exit 2; }
fi
export PGPASSWORD

mkdir -p "$OUTDIR" || exit 1
NAME="${DB}-$(date +%Y%m%d-%H%M%S)"
DEST="${OUTDIR%/}/${NAME}"

echo "Dumping ${DB} from ${HOST} to ${DEST} ..."
if ! pg_dump -h "$HOST" -p "$PORT" -U postgres -Fd -f "$DEST" "$DB"; then
    echo "error: pg_dump failed" >&2
    rm -rf "$DEST"
    exit 1
fi

if [ "$ZIP" -eq 1 ]; then
    # zip from inside the output dir so the archive holds <name>/... only.
    if (cd "${OUTDIR%/}" && zip -q -r "${NAME}.zip" "$NAME"); then
        rm -rf "$DEST"
        echo "Backup written to ${DEST}.zip"
    else
        echo "error: zip failed; the unzipped dump is still at ${DEST}" >&2
        exit 1
    fi
else
    echo "Backup written to ${DEST}"
fi
