#!/usr/bin/env bash
# Restores a VERIFIED pg-backup.sh backup into a real target database.
# Used for the cutover (old Render DB -> new database) and for rollback.
# Run pg-restore-test.sh on the same backup first; this script refuses to run
# if the checksum does not match.
#
#   pg-restore-into.sh <backup-dir> --target render-new --confirm render-new [--replace]
#
# Target URL (never printed): $TARGET_DATABASE_URL, or the chmod-600 file
#   ${TARGET_DATABASE_URL_FILE:-~/.nexusos-secrets/<target>-target-db-url}
# Default: the target's public schema must be EMPTY (a freshly created database).
# --replace: for rollback into a database that already has data. Takes a
#   safety backup of the target first (pg-backup.sh, label <target>-pre-replace),
#   then drops and recreates schema public, then restores.
# The restore runs in a single transaction (--single-transaction): it either
# lands completely or not at all.
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"
here="$(cd "$(dirname "$0")" && pwd)"

dir=""; target=""; confirm=""; replace=0
while [ $# -gt 0 ]; do case "$1" in
  --target) target="$2"; shift 2 ;; --confirm) confirm="$2"; shift 2 ;; --replace) replace=1; shift ;;
  -h|--help) sed -n '2,19p' "$0"; exit 0 ;; -*) die "unknown flag $1" ;; *) dir="$1"; shift ;; esac; done
[ -n "$dir" ] && [ -d "$dir" ] || die "usage: pg-restore-into.sh <backup-dir> --target <label> --confirm <label> [--replace]"
[[ "$target" =~ ^[a-z0-9-]+$ ]] || die "--target is required"
[ "$confirm" = "$target" ] || die "--confirm must repeat the target label ($target)"
dir="$(cd "$dir" && pwd)"
# shellcheck disable=SC1091
. "$dir/meta.env"
[ "$(sha256_of "$dir/nexusos.dump")" = "$sha256" ] || die "checksum mismatch: $dir/nexusos.dump"
[ "$label" != "$target" ] || die "source and target labels are both '$target'; refusing (restoring a database onto itself?)"

target_file="${TARGET_DATABASE_URL_FILE:-$HOME/.nexusos-secrets/$target-target-db-url}"
load_url TARGET_DATABASE_URL "$target_file"
probe="$(pgc postgres:16 sh -c 'psql "$PGURL" -XAtqc "show server_version_num"')" || die "cannot connect to target $target"
tmajor=$(( probe / 10000 )); cmajor=$(( server_major > tmajor ? server_major : tmajor )); img="postgres:$cmajor"
scalar() { SQL="$1" pgc "$img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL"'; }
existing="$(scalar "select count(*) from pg_tables where schemaname='public'")"
log "target $target: PostgreSQL major $tmajor, $existing existing public tables; backup from $label ($created_utc, alembic $alembic_revision)"
[ "$tmajor" -ge "$server_major" ] || echo "WARNING: target major $tmajor < source major $server_major; restore may fail on newer syntax" >&2

if [ "$existing" != 0 ]; then
  [ "$replace" = 1 ] || die "target public schema is not empty ($existing tables). Use --replace only for a deliberate rollback."
  log "safety backup of target before replace"
  SOURCE_DATABASE_URL="$PGURL" "$here/pg-backup.sh" --label "$target-pre-replace" --out "$HOME/.nexusos-backups/$target-pre-replace-$(date -u +%Y%m%dT%H%M%SZ)" \
    || [ "${ALLOW_CONCURRENT_WRITES:-0}" = 1 ] || die "safety backup failed; nothing changed"
  load_url TARGET_DATABASE_URL "$target_file"
  log "dropping and recreating schema public on $target"
  scalar "set client_min_messages = warning; drop schema public cascade; create schema public;" >/dev/null
fi

log "pg_restore --single-transaction --exit-on-error --no-owner --no-acl"
PGC_MOUNT="$dir:/b:ro" pgc "$img" sh -c 'pg_restore --dbname="$PGURL" --no-owner --no-acl --exit-on-error --single-transaction /b/nexusos.dump'

work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
SQL="$ROWCOUNT_SQL" pgc "$img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL" | psql "$PGURL" -XAtq -v ON_ERROR_STOP=1' | sort > "$work/actual"
if diff -u "$dir/rowcounts.txt" "$work/actual"; then log "row counts match ($tables tables)"; else die "row counts differ after restore into $target"; fi
rev="$(scalar 'select version_num from alembic_version')"
[ "$rev" = "$alembic_revision" ] || die "alembic revision on target is $rev, expected $alembic_revision"
log "restore into $target OK: alembic $rev, users=$users companies=$companies"
echo "Next: deploy the backend (bin/start runs 'alembic upgrade head' when MIGRATE_ON_START=true), then run the acceptance checklist."
