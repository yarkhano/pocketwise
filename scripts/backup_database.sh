#!/usr/bin/env bash
# Create a PostgreSQL custom-format backup and prove the archive is readable.
#
# Connection comes from the environment (or ~/.pgpass). No password is ever
# placed on the command line or printed.
#
#   PGHOST (localhost)  PGPORT (5432)  PGUSER (pocketwise)  PGDATABASE (pocketwise)
#   PGPASSWORD (optional)  BACKUP_DIR (./backups)
#
# A successful dump does not prove recovery: restore it with
# scripts/restore_database.sh into a separate database and compare a known row.
set -euo pipefail

PGHOST="${PGHOST:-localhost}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-pocketwise}"
PGDATABASE="${PGDATABASE:-pocketwise}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
export PGHOST PGPORT PGUSER PGDATABASE

TABLES=(users categories transactions budgets reminders quick_templates auth_sessions)

command -v pg_dump >/dev/null 2>&1 || { echo "ERROR: pg_dump not found on PATH." >&2; exit 1; }
command -v pg_restore >/dev/null 2>&1 || { echo "ERROR: pg_restore not found on PATH." >&2; exit 1; }

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FINAL="$BACKUP_DIR/${PGDATABASE}_${STAMP}.dump"
PARTIAL="${FINAL}.partial"

cleanup() { rm -f "$PARTIAL"; }
trap cleanup EXIT

echo "Dumping database '$PGDATABASE' on $PGHOST:$PGPORT as $PGUSER ..."
if ! pg_dump --format=custom --no-owner --file="$PARTIAL"; then
  echo "ERROR: pg_dump failed; no backup was created." >&2
  exit 1
fi

if ! LISTING="$(pg_restore --list "$PARTIAL")"; then
  echo "ERROR: the archive cannot be read by pg_restore." >&2
  exit 1
fi

for table in "${TABLES[@]}"; do
  if ! grep -Eq " TABLE public ${table}( |$)" <<<"$LISTING"; then
    echo "ERROR: archive is missing table '$table'." >&2
    exit 1
  fi
done

mv "$PARTIAL" "$FINAL"
trap - EXIT
echo "Backup complete: $FINAL"