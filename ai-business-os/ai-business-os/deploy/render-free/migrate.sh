#!/bin/sh
# Explicit, controlled schema migration for a NexusOS release (owner decision,
# 13 Dec 2026: migrations run as a release step over the DIRECT connection,
# never on application start; MIGRATE_ON_START=false in render.yaml).
#
# Usage (from the repository root, on the operator's machine):
#   deploy/render-free/migrate.sh <file-holding-the-direct-url> [check|upgrade]
#     check   (default) show current revision, pending migrations and what the
#             permission seed would add (dry run, rolled back); changes nothing
#     upgrade run `alembic upgrade head`, `alembic check`, then the idempotent
#             permission seed (python -m app.db.seed)
#
# The seed is part of every release: with MIGRATE_ON_START=false bin/start
# also skips it (SEED_ON_START defaults to MIGRATE_ON_START), and data
# restored from before a module existed lacks that module's permissions:
# registration then fails with "Permission catalog is not seeded".
#
# The direct URL is the Neon host WITHOUT "-pooler" (CREATE INDEX CONCURRENTLY
# and transactional DDL need a real session). It is read from a file (mode
# 600) and passed to the container through an env file that is deleted on exit;
# it never appears in argv, logs or this script's output. TLS is verify-full
# against the container's system CA bundle; a weaker mode is refused.
set -eu
url_file="${1:?usage: migrate.sh <direct-url-file> [check|upgrade]}"
action="${2:-check}"
case "$action" in check|upgrade) ;; *) echo "action must be check or upgrade" >&2; exit 2;; esac
[ -r "$url_file" ] || { echo "cannot read $url_file" >&2; exit 2; }
perm=$(stat -f '%Lp' "$url_file" 2>/dev/null || stat -c '%a' "$url_file")
[ "$perm" = "600" ] || [ "$perm" = "400" ] || { echo "$url_file must be mode 600 (is $perm)" >&2; exit 2; }
url=$(tr -d '\n' < "$url_file")
case "$url" in *-pooler.*) echo "refusing: this is the POOLED host; migrations need the direct host" >&2; exit 2;; esac

root=$(git rev-parse --show-toplevel)
backend="$root/ai-business-os/ai-business-os/backend"
tmp=$(mktemp -d); trap 'rm -f "$tmp/env"; rmdir "$tmp"' EXIT; chmod 700 "$tmp"
umask 077
{
  printf 'DATABASE_URL=%s\n' "$url"
  printf 'DB_SSL_MODE=verify-full\n'
  printf 'PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt\n'
  printf 'DB_POOL_MODE=direct\n'
  printf 'ENVIRONMENT=development\n'                     # only alembic and the seed run; no app config checks needed
  printf 'SECRET_KEY=migration-runner-not-used-for-tokens-000000\n'
  printf 'REDIS_URL=redis://127.0.0.1:1/0\n'
} > "$tmp/env"
unset url

image="nexusos-migrate:$(git -C "$root" rev-parse --short HEAD)"
docker build -q -t "$image" "$backend" >/dev/null
echo "migrate: commit $(git -C "$root" rev-parse --short HEAD), action $action, direct connection, TLS verify-full"
if [ "$action" = check ]; then
  docker run --rm --env-file "$tmp/env" --entrypoint sh "$image" -c \
    'echo "current:"; alembic current 2>&1 | tail -1; echo "pending:"; alembic history -r current:head 2>&1 | grep -v "(head)" || true; alembic current 2>&1 | grep -q "(head)" && echo "-> already at head"; echo "seed (dry run):"; python -m app.db.seed --dry-run'
else
  docker run --rm --env-file "$tmp/env" --entrypoint sh "$image" -c \
    'alembic upgrade head && alembic current 2>&1 | tail -1 && alembic check && python -m app.db.seed'
fi
docker image rm "$image" >/dev/null 2>&1 || true
