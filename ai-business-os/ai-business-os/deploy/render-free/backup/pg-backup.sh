#!/usr/bin/env bash
# Logical backup of a NexusOS PostgreSQL database (Render Postgres, or Neon if approved).
#
#   pg-backup.sh --label render  [--out DIR]
#   pg-backup.sh --label render-new [--out DIR]  # rollback dump of the new database
#
# Connection URL (never printed, never passed on a command line):
#   $SOURCE_DATABASE_URL, or else the file ${SOURCE_DATABASE_URL_FILE:-~/.nexusos-secrets/<label>-db-url}
#   which must be owned by you and chmod 600. Keep it outside any Git repo.
#
# Produces in DIR (default ~/.nexusos-backups/<label>-<UTC timestamp>/, mode 700):
#   nexusos.dump         pg_dump custom format, --no-owner --no-acl
#   nexusos.dump.sha256  checksum (sha256sum format)
#   rowcounts.txt        exact per-table row counts, captured before AND after
#                        the dump; the script fails if they differ (writes
#                        during the dump), unless ALLOW_CONCURRENT_WRITES=1
#   meta.env             server/pg_dump versions, alembic revision, TOC size,
#                        users/companies counts
# Requires: docker. Client tools run from the official postgres image whose
# major version matches the server (override with PG_CLIENT_IMAGE).
# Optional: DOCKER_NETWORK (to reach a database container on a local network).
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"

label=""; out=""
while [ $# -gt 0 ]; do case "$1" in
  --label) label="$2"; shift 2 ;; --out) out="$2"; shift 2 ;;
  -h|--help) sed -n '2,25p' "$0"; exit 0 ;; *) die "unknown argument $1" ;; esac; done
[[ "$label" =~ ^[a-z0-9-]+$ ]] || die "--label is required (e.g. render, render-new, neon)"
command -v docker >/dev/null || die "docker is required"

load_url SOURCE_DATABASE_URL "${SOURCE_DATABASE_URL_FILE:-$HOME/.nexusos-secrets/$label-db-url}"
ts="$(date -u +%Y%m%dT%H%M%SZ)"
out="${out:-$HOME/.nexusos-backups/$label-$ts}"
mkdir -p "$out"; chmod 700 "$out"; out="$(cd "$out" && pwd)"
[ -z "$(ls -A "$out")" ] || die "output directory $out is not empty"

log "source: $label (URL masked); probing server version"
probe_image="${PG_CLIENT_IMAGE:-postgres:16}"
server_num="$(pgc "$probe_image" sh -c 'psql "$PGURL" -XAtqc "show server_version_num"')" || die "cannot connect to the $label database"
major=$(( server_num / 10000 ))
img="${PG_CLIENT_IMAGE:-postgres:$major}"
[ "$major" -ge 12 ] || die "unexpected server version $server_num"
server_version="$(pgc "$img" sh -c 'psql "$PGURL" -XAtqc "show server_version"')"
log "server PostgreSQL $server_version; client image $img"

counts() { SQL="$ROWCOUNT_SQL" pgc "$img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL" | psql "$PGURL" -XAtq -v ON_ERROR_STOP=1' | sort; }
scalar() { SQL="$1" pgc "$img" sh -c 'psql "$PGURL" -XAtq -c "$SQL"' 2>/dev/null || echo "n/a"; }

counts > "$out/rowcounts.before"
alembic_rev="$(scalar 'select version_num from alembic_version')"
log "alembic revision at source: $alembic_rev; $(wc -l < "$out/rowcounts.before" | tr -d ' ') tables"

log "pg_dump (custom format, --no-owner --no-acl)"
PGC_MOUNT="$out:/out" pgc "$img" sh -c 'pg_dump --dbname="$PGURL" --format=custom --compress=6 --no-owner --no-acl --file=/out/nexusos.dump'
[ -s "$out/nexusos.dump" ] || die "dump is empty or not visible on the host (is $out inside a Docker Desktop shared folder, e.g. under \$HOME?)"

counts > "$out/rowcounts.after"
if ! diff -q "$out/rowcounts.before" "$out/rowcounts.after" >/dev/null; then
  diff "$out/rowcounts.before" "$out/rowcounts.after" | sed 's/=.*//' >&2 || true
  [ "${ALLOW_CONCURRENT_WRITES:-0}" = 1 ] || die "row counts changed during the dump (writes in progress). Stop writers (maintenance) and re-run."
  echo "WARNING: concurrent writes detected; restore verification will compare against post-dump counts" >&2
fi
mv "$out/rowcounts.after" "$out/rowcounts.txt"; rm -f "$out/rowcounts.before"

toc="$(PGC_MOUNT="$out:/out:ro" pgc "$img" sh -c 'pg_restore --list /out/nexusos.dump' | grep -vc '^;')"
dump_ver="$(pgc "$img" pg_dump --version | sed 's/^pg_dump (PostgreSQL) //')"
users="$(grep -E '^public\.users=' "$out/rowcounts.txt" | cut -d= -f2 || true)"
companies="$(grep -E '^public\.companies=' "$out/rowcounts.txt" | cut -d= -f2 || true)"
sum="$(sha256_of "$out/nexusos.dump")"
echo "$sum  nexusos.dump" > "$out/nexusos.dump.sha256"
{
  kv() { printf '%s=%q\n' "$1" "$2"; }
  kv label "$label"; kv created_utc "$ts"; kv server_version "$server_version"; kv server_major "$major"
  kv pg_dump_version "$dump_ver"; kv client_image "$img"; kv alembic_revision "$alembic_rev"
  kv toc_entries "$toc"; kv tables "$(wc -l < "$out/rowcounts.txt" | tr -d ' ')"
  kv users "${users:-n/a}"; kv companies "${companies:-n/a}"; kv sha256 "$sum"
} > "$out/meta.env"
chmod 600 "$out"/*
log "backup OK -> $out"
sed 's/^/  /' "$out/meta.env"
