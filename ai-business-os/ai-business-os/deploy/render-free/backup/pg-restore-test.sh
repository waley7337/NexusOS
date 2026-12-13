#!/usr/bin/env bash
# Proves a pg-backup.sh backup restores and migrates cleanly, WITHOUT touching
# any real database: restores into a throwaway local postgres container on an
# --internal Docker network (no published port, no internet), then checks:
#   1. sha256 of the dump matches
#   2. pg_restore --list entry count == count recorded at backup time
#   3. restore with --exit-on-error (FKs/constraints are re-validated by Postgres)
#   4. exact per-table row counts == counts captured at backup time
#   5. integrity: no NOT VALID constraints, no invalid indexes, zero FK orphans
#   6. users / companies counts == backup metadata
#   7. alembic current == revision recorded at backup (or EXPECTED_ALEMBIC_REVISION)
#   8. migration rehearsal (default on, UPGRADE_REHEARSAL=0 to skip):
#      alembic upgrade head with the release image -> current == heads,
#      `alembic check` clean, integrity re-checked, users/companies unchanged
#
#   pg-restore-test.sh <backup-dir>
# Env: BACKEND_IMAGE  image of the code you will deploy (default: built from
#                     this checkout's backend/ as nexusos-backend:restore-test)
#      RESTORE_PG_IMAGE  target server image (default postgres:16)
. "$(cd "$(dirname "$0")" && pwd)/lib.sh"

dir="${1:?usage: pg-restore-test.sh <backup-dir>}"; dir="$(cd "$dir" && pwd)"
for f in nexusos.dump nexusos.dump.sha256 rowcounts.txt meta.env; do [ -f "$dir/$f" ] || die "missing $dir/$f"; done
# shellcheck disable=SC1091
. "$dir/meta.env"
command -v docker >/dev/null || die "docker is required"

pass=0; fail=0
check() { if [ "$2" = "$3" ]; then echo "PASS  $1 ($2)"; pass=$((pass+1)); else echo "FAIL  $1: expected [$3] got [$2]"; fail=$((fail+1)); fi; }

check "1 sha256" "$(sha256_of "$dir/nexusos.dump")" "$sha256"
[ "$fail" -eq 0 ] || die "checksum mismatch: the dump is corrupt or was modified; not restoring it"

target_img="${RESTORE_PG_IMAGE:-postgres:16}"
target_major="${target_img##*:}"; target_major="${target_major%%-*}"
client_major=$(( server_major > target_major ? server_major : target_major ))
client_img="postgres:$client_major"   # pg_restore must be >= the pg_dump that wrote the archive

if [ -z "${BACKEND_IMAGE:-}" ]; then
  BACKEND_IMAGE=nexusos-backend:restore-test
  log "building $BACKEND_IMAGE from this checkout"
  docker build -q -t "$BACKEND_IMAGE" "$(cd "$(dirname "$0")/../../../backend" && pwd)" >/dev/null
fi

id="nxrt-$$-$RANDOM"; net="$id-net"; db="$id-pg"
work="$(mktemp -d)"
cleanup() { docker rm -f "$db" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT
pw="$(openssl rand -hex 16)"
docker network create --internal "$net" >/dev/null
docker run -d --name "$db" --network "$net" -e POSTGRES_PASSWORD="$pw" -e POSTGRES_DB=restore "$target_img" >/dev/null
until docker exec "$db" pg_isready -U postgres -d restore >/dev/null 2>&1; do sleep 1; done; sleep 2
export PGURL="postgresql://postgres:$pw@$db:5432/restore" PGSSLMODE=disable DOCKER_NETWORK="$net"
log "throwaway target: $target_img on internal network $net (no published ports)"

toc_now="$(PGC_MOUNT="$dir:/b:ro" pgc "$client_img" sh -c 'pg_restore --list /b/nexusos.dump' | grep -vc '^;')"
check "2 pg_restore --list entries" "$toc_now" "$toc_entries"

if PGC_MOUNT="$dir:/b:ro" pgc "$client_img" sh -c 'pg_restore --dbname="$PGURL" --no-owner --no-acl --exit-on-error /b/nexusos.dump'; then
  check "3 pg_restore --exit-on-error" ok ok
else
  check "3 pg_restore --exit-on-error" failed ok
fi

counts() { SQL="$ROWCOUNT_SQL" pgc "$client_img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL" | psql "$PGURL" -XAtq -v ON_ERROR_STOP=1' | sort; }
scalar() { SQL="$1" pgc "$client_img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL"'; }
counts > "$work/actual" 2>/dev/null || true
if diff -u "$dir/rowcounts.txt" "$work/actual" > "$work/diff"; then
  check "4 per-table row counts ($tables tables)" match match
else
  sed 's/^/      /' "$work/diff" | head -40; check "4 per-table row counts" mismatch match
fi
rm -f "$work/actual" "$work/diff"

integrity() { # $1 = label suffix
  check "5$1 NOT VALID constraints" "$(scalar "select count(*) from pg_constraint where not convalidated")" 0
  check "5$1 invalid indexes" "$(scalar "select count(*) from pg_index where not indisvalid")" 0
  local fks orphans
  fks="$(scalar "select count(*) from pg_constraint where contype='f'")"
  orphans="$(SQL="$FK_ORPHAN_GEN_SQL" pgc "$client_img" sh -c 'psql "$PGURL" -XAtq -v ON_ERROR_STOP=1 -c "$SQL" | psql "$PGURL" -XAtq -v ON_ERROR_STOP=1' | awk -F'|' '$2>0{print $1"="$2}')"
  check "5$1 FK orphan rows across $fks foreign keys" "${orphans:-none}" none
}
integrity ""
uc() { scalar "select (select count(*) from users)||'/'||(select count(*) from companies)" 2>/dev/null || echo n/a; }
check "6 users/companies" "$(uc)" "$users/$companies"

backend() { docker run --rm --network "$net" -e DATABASE_URL="$PGURL" -e SECRET_KEY="restore-test-$pw" \
  -e ENVIRONMENT=development -e RATE_LIMIT_ENABLED=false "$BACKEND_IMAGE" sh -c "$1" 2>&1; }
rev() { backend 'alembic current 2>/dev/null' | awk '/^[0-9a-f]+/{print $1}' | tail -1; }
check "7 alembic current == backup revision" "$(rev)" "${EXPECTED_ALEMBIC_REVISION:-$alembic_revision}"

if [ "${UPGRADE_REHEARSAL:-1}" = 1 ]; then
  heads="$(backend 'alembic heads 2>/dev/null' | awk '/^[0-9a-f]+/{print $1}')"
  [ "$(echo "$heads" | wc -l | tr -d ' ')" = 1 ] || die "release image has multiple alembic heads: $heads"
  log "migration rehearsal: $alembic_revision -> $heads"
  backend 'alembic upgrade head' | grep -E "Running upgrade|ERROR|Error" | sed 's/^/      /' || true
  check "8 alembic current == release head" "$(rev)" "$heads"
  out="$(backend 'alembic check')"
  if echo "$out" | grep -q "No new upgrade operations detected"; then check "8 alembic check" clean clean; else echo "$out" | tail -15 | sed 's/^/      /'; check "8 alembic check" drift clean; fi
  integrity " (after upgrade)"
  check "8 users/companies unchanged by migrations" "$(uc)" "$users/$companies"
fi

echo "restore-test: passed=$pass failed=$fail  (backup $label $created_utc, alembic $alembic_revision)"
[ "$fail" -eq 0 ]
