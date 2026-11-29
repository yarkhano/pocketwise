#!/usr/bin/env bash
# Restore a backup into a NEW, explicitly named database and verify it.
#
#   scripts/restore_database.sh <archive.dump> <new_database_name>
#
# Environment (no passwords on the command line):
#   PGHOST (localhost)  PGPORT (5432)
#   PGUSER (pocketwise)          role that will own and populate the new database
#   RESTORE_ADMIN_USER (postgres) role allowed to CREATE DATABASE
#   PGDATABASE                   the LIVE database name (refused as a target)
#   CHECK_NOTE / CHECK_AMOUNT    optional: a known transaction to find after restore,
#                                e.g. CHECK_NOTE=Lunch CHECK_AMOUNT=350.50
# Passwords come from ~/.pgpass, PGPASSWORD, or interactive prompts.
set -euo pipefail

usage() {
  echo "Usage: $0 <archive.dump> <new_database_name>" >&2
  exit 2
}
[ "$#" -eq 2 ] || usage

ARCHIVE="$1"
TARGET="$2"

PGHOST="${PGHOST:-localhost}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-pocketwise}"
ADMIN_USER="${RESTORE_ADMIN_USER:-postgres}"
LIVE_DB="${PGDATABASE:-pocketwise}"
export PGHOST PGPORT
unset PGDATABASE

TABLES=(users categories transactions budgets reminders quick_templates auth_sessions)

for tool in pg_restore psql createdb; do
  command -v "$tool" >/dev/null 2>&1 || { echo "ERROR: $tool not found on PATH." >&2; exit 1; }
done

# Identity validation: the target must be a clearly separate, new database.
if ! [[ "$TARGET" =~ ^pocketwise_[a-z0-9_]{1,40}$ ]]; then
  echo "ERROR: target name must match ^pocketwise_[a-z0-9_]+$ (for example pocketwise_restore)." >&2
  exit 1
fi
case "$TARGET" in
  "$LIVE_DB"|pocketwise|postgres|template0|template1)
    echo "ERROR: refusing to restore into the live or a system database ('$TARGET')." >&2
    exit 1
    ;;
esac

[ -f "$ARCHIVE" ] || { echo "ERROR: archive not found: $ARCHIVE" >&2; exit 1; }
pg_restore --list "$ARCHIVE" >/dev/null || { echo "ERROR: not a readable pg_restore archive." >&2; exit 1; }

EXISTS="$(psql -h "$PGHOST" -p "$PGPORT" -U "$ADMIN_USER" -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname = '$TARGET'")"
if [ "$EXISTS" = "1" ]; then
  echo "ERROR: database '$TARGET' already exists. Choose a NEW name or drop the practice database yourself." >&2
  exit 1
fi

echo "Creating new database '$TARGET' owned by '$PGUSER' (admin role: $ADMIN_USER) ..."
createdb -h "$PGHOST" -p "$PGPORT" -U "$ADMIN_USER" -O "$PGUSER" "$TARGET"

echo "Restoring '$ARCHIVE' into '$TARGET' ..."
if ! pg_restore --exit-on-error --no-owner --no-privileges \
      -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TARGET" "$ARCHIVE"; then
  echo "ERROR: restore stopped at the first failure. '$TARGET' is left for inspection." >&2
  exit 1
fi

echo "Row counts in '$TARGET':"
for table in "${TABLES[@]}"; do
  rows="$(psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TARGET" -tAc "SELECT count(*) FROM public.${table}")"
  printf '  %-16s %s\n' "$table" "$rows"
done

if [ -n "${CHECK_NOTE:-}" ] && [ -n "${CHECK_AMOUNT:-}" ]; then
  found="$(psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$TARGET" -tA \
    -v note="$CHECK_NOTE" -v amount="$CHECK_AMOUNT" <<'SQL'
SELECT count(*) FROM public.transactions WHERE note = :'note' AND amount = :'amount'::numeric;
SQL
)"
  if [ "${found:-0}" -ge 1 ]; then
    echo "Known transaction check PASSED (note='$CHECK_NOTE', amount=$CHECK_AMOUNT)."
  else
    echo "ERROR: known transaction (note='$CHECK_NOTE', amount=$CHECK_AMOUNT) not found." >&2
    exit 1
  fi
fi

echo "Restore into '$TARGET' completed."