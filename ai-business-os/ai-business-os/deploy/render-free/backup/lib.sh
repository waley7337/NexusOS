# Shared helpers for the NexusOS backup scripts. Sourced, not executed.
# Rules: never print a connection URL; never `set -x`; files are created 0600.
set -euo pipefail
umask 077

die() { echo "ERROR: $*" >&2; exit 1; }
log() { echo "[$(date -u +%H:%M:%SZ)] $*"; }
# Mask credentials in anything that might echo a URL (libpq errors print the
# host, never the password, but filter defensively).
mask() { sed -E 's#(postgres(ql)?(\+[a-z0-9]+)?://)[^@/ ]*@#\1***@#g; s#password=[^ ]*#password=***#g'; }

sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

# load_url VAR_NAME FILE_PATH -> exports PGURL (libpq form) without printing it.
# Prefers the env var; otherwise reads the file, which must be a regular file
# owned by the current user with no group/other permissions (0600 or 0400).
load_url() {
  local var="$1" file="$2" url=""
  if [ -n "${!var:-}" ]; then
    url="${!var}"
  else
    [ -f "$file" ] || die "no $var set and no URL file at $file"
    [ -O "$file" ] || die "$file is not owned by $(id -un)"
    local mode; mode=$(stat -f '%Lp' "$file" 2>/dev/null || stat -c '%a' "$file")
    case "$mode" in 600|400) ;; *) die "$file has mode $mode; run: chmod 600 '$file'" ;; esac
    url="$(tr -d '\r\n' < "$file")"
  fi
  [ -n "$url" ] || die "connection URL is empty"
  # SQLAlchemy driver suffix is not understood by libpq.
  url="${url/postgresql+asyncpg:\/\//postgresql://}"
  case "$url" in postgres://*|postgresql://*) ;; *) die "URL must start with postgres:// or postgresql://" ;; esac
  export PGURL="$url"
  # Remote managed databases (Render external URL, Railway TCP proxy) need TLS.
  if [[ "$url" != *sslmode=* ]] && [ -z "${PGSSLMODE:-}" ]; then export PGSSLMODE=require; fi
}

# Run a postgres client image with PGURL/PGSSLMODE passed by NAME (-e VAR),
# so the value never appears in argv / `ps` / shell history.
pgc() { # pgc IMAGE cmd...
  local image="$1"; shift
  docker run --rm -i -e PGURL -e PGSSLMODE -e SQL ${DOCKER_NETWORK:+--network "$DOCKER_NETWORK"} \
    ${PGC_MOUNT:+-v "$PGC_MOUNT"} "$image" "$@" 2> >(mask >&2)
}

ROWCOUNT_SQL="select coalesce(string_agg(format('select %L||''=''||count(*) from %I.%I', schemaname||'.'||tablename, schemaname, tablename), ' union all ' order by schemaname, tablename), 'select 1 where false') from pg_tables where schemaname not in ('pg_catalog','information_schema')"

# One SELECT per foreign key: child rows whose (non-null) key has no parent.
# MATCH SIMPLE semantics: rows with any NULL key column are skipped.
FK_ORPHAN_GEN_SQL="select format('select %L||''|''||count(*) from %s c where %s and not exists (select 1 from %s p where %s);',
  con.conname, con.conrelid::regclass,
  (select string_agg(format('c.%I is not null', a.attname), ' and ') from unnest(con.conkey) k(n) join pg_attribute a on a.attrelid=con.conrelid and a.attnum=k.n),
  con.confrelid::regclass,
  (select string_agg(format('p.%I = c.%I', pa.attname, ca.attname), ' and ') from unnest(con.conkey, con.confkey) u(ck, fk) join pg_attribute ca on ca.attrelid=con.conrelid and ca.attnum=u.ck join pg_attribute pa on pa.attrelid=con.confrelid and pa.attnum=u.fk))
from pg_constraint con where con.contype='f' order by con.conname"
