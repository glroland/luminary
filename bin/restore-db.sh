#!/usr/bin/env bash
#
# Restore a backup made by bin/backup-db.sh into a Postgres database.
#
# Usage: bin/restore-db.sh [-f] [-O] [-p port] <hostname> <database> <backup>
#   e.g. bin/restore-db.sh db.home.glroland.com luminary-restored ~/backups/luminary-20260101-120000.zip
#
# <backup> is either the dump folder or the .zip made with backup-db.sh -z.
# Connects to <hostname> as the "postgres" admin user and prompts for its
# password (or set PGPASSWORD to skip the prompt). The target <database> is
# created if it doesn't exist. If it already exists the script refuses, unless
# -f is given, which DROPS it first and recreates it (destructive; asks you to
# type the database name to confirm). -O restores without the original object
# owners/privileges (use it when the roles in the dump, e.g. "luminary", don't
# exist on the target server). -p sets the port (default 5432).
#
# The database is created with CONNECTION LIMIT 0, which keeps out everyone but
# superusers: an API or worker that connects mid-restore creates tables and
# indexes of its own and makes pg_restore fail with "already exists". The limit
# is lifted only when the restore succeeds.
#
# Requires psql, pg_restore (and unzip for a .zip backup).
#
# Exit codes: 0 done, 1 failed, 2 bad usage.

set -uo pipefail

usage() { sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

FORCE=0
NOOWNER=()
PORT=5432
while getopts "fOp:h" opt; do
    case "$opt" in
        f) FORCE=1 ;;
        O) NOOWNER=(--no-owner --no-privileges) ;;
        p) PORT="$OPTARG" ;;
        h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
shift $((OPTIND - 1))

if [ $# -ne 3 ]; then usage >&2; exit 2; fi
HOST="$1"; DB="$2"; BACKUP="$3"

for c in psql pg_restore; do
    command -v "$c" >/dev/null || { echo "error: $c not found" >&2; exit 1; }
done

TMP=""
cleanup() { [ -n "$TMP" ] && rm -rf "$TMP"; }
trap cleanup EXIT

if [ -d "$BACKUP" ]; then
    DUMP="$BACKUP"
elif [ -f "$BACKUP" ] && [[ "$BACKUP" == *.zip ]]; then
    command -v unzip >/dev/null || { echo "error: unzip not found" >&2; exit 1; }
    TMP="$(mktemp -d)" || exit 1
    unzip -q "$BACKUP" -d "$TMP" || { echo "error: unzip failed" >&2; exit 1; }
    TOC="$(find "$TMP" -name toc.dat -print -quit)"
    [ -n "$TOC" ] || { echo "error: no pg_dump directory found in $BACKUP" >&2; exit 1; }
    DUMP="$(dirname "$TOC")"
else
    echo "error: $BACKUP is not a folder or .zip file" >&2
    exit 2
fi
[ -f "$DUMP/toc.dat" ] || { echo "error: $DUMP is not a pg_dump directory (no toc.dat)" >&2; exit 2; }

if [ -z "${PGPASSWORD:-}" ]; then
    read -r -s -p "Password for postgres@${HOST}: " PGPASSWORD
    echo
    [ -n "$PGPASSWORD" ] || { echo "error: empty password" >&2; exit 2; }
fi
export PGPASSWORD

PSQL=(psql -h "$HOST" -p "$PORT" -U postgres -d postgres -v ON_ERROR_STOP=1 -X -q -v "db=$DB")

# SQL goes in on stdin, not -c: psql only expands :'db' / :"db" variables there.
EXISTS="$("${PSQL[@]}" -tA <<< "SELECT 1 FROM pg_database WHERE datname = :'db'")" \
    || { echo "error: cannot connect to ${HOST}" >&2; exit 1; }

if [ -n "$EXISTS" ]; then
    if [ "$FORCE" -ne 1 ]; then
        echo "error: database \"$DB\" already exists on ${HOST}; use -f to drop and replace it" >&2
        exit 1
    fi
    read -r -p "This will DROP database \"$DB\" on ${HOST}. Type its name to confirm: " CONFIRM
    [ "$CONFIRM" = "$DB" ] || { echo "aborted" >&2; exit 1; }
    echo "Dropping ${DB} ..."
    "${PSQL[@]}" <<< 'DROP DATABASE :"db" WITH (FORCE)' || exit 1
fi

echo "Creating ${DB} ..."
"${PSQL[@]}" <<< 'CREATE DATABASE :"db" CONNECTION LIMIT 0' || exit 1

echo "Restoring ${DUMP} into ${DB} on ${HOST} ..."
if ! pg_restore -h "$HOST" -p "$PORT" -U postgres -d "$DB" --exit-on-error ${NOOWNER[@]+"${NOOWNER[@]}"} "$DUMP"; then
    echo "error: pg_restore failed; database \"$DB\" is partially restored (drop it or rerun with -f)" >&2
    exit 1
fi
"${PSQL[@]}" <<< 'ALTER DATABASE :"db" CONNECTION LIMIT -1' \
    || { echo "error: restored, but \"$DB\" still refuses connections (CONNECTION LIMIT 0)" >&2; exit 1; }
echo "Restore complete."
