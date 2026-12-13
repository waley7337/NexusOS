# Runbook: NexusOS API on Render Free + Neon Free + Upstash Free

Status: **prepared, not executed.** Every step that creates an account, provisions a resource, deploys, or could cost money is the owner's, and needs the owner's go-ahead at that step.

Approved architecture (owner, 2026-12-13): Render Free runs the API, Neon Free (EU Frankfurt) is the database, Upstash Free is Redis, Vercel serves the frontends. EUR 0 in total.

Companion docs in this directory:
- DATA-STORES.md: Neon and Upstash design, limits, evidence
- ENVIRONMENT.md: every variable
- LIMITATIONS.md: Render free facts and measurements
- COST-GUARDRAILS.md: EUR 0 checks
- SEC-001.md: proxy trust and HSTS

Blueprint: `/render.yaml` at the repo root.

| Tool | Purpose |
|---|---|
| `backup/pg-backup.sh` | Logical dump (custom format) with sha256, exact per-table row counts before/after, alembic revision. Never prints URLs. |
| `backup/pg-restore-test.sh` | Restores a dump into a throwaway local postgres:16 on an `--internal` Docker network. Runs 15 checks: checksum, TOC, row counts, FK orphans, invalid constraints/indexes, alembic revision, then a migration rehearsal to the release head and `alembic check`. |
| `backup/pg-restore-into.sh` | Restores a verified dump into a real target in one transaction. Refuses a non-empty target unless `--replace`, which takes a safety dump first. Re-checks row counts. |
| `acceptance/acceptance.sh` | Black-box: health, readiness, HSTS and security headers, CORS for both origins plus a foreign one, auth 401s. `--tenants` (staging only, writes data) proves cross-tenant reads are refused. |
| `acceptance/refresh_race_http.py` | SEC-1 refresh race over HTTP. |
| `~/Projects/.nexus-verify-tools/sec001_blackbox.sh` | Rate limiter (needs Upstash) and XFF spoofing. |

Secrets live only in `~/.nexusos-secrets/` (directory 700, files 600), outside every repo. Copy URLs with `pbpaste > file; chmod 600 file; pbcopy < /dev/null`. Never paste them into chat, a commit, a ticket or a command line.

Local dry-run status: every script above was run locally against a **fixture** database (acceptance data generated during verification, not production data). Results: `pg-backup.sh` OK, `pg-restore-test.sh` 15/15, `pg-restore-into.sh` row counts match, and it refuses a non-empty target.

## 0. Preconditions

- [ ] `release/2026-12-remediation` is merged to `main` (Render deploys `main`). This branch is based on it.
- [ ] This branch is merged.
- [x] Owner has accounts on Render (existing), Neon (`nexusos-production`) and Upstash (`nexusos-ratelimit`), with **no payment method** on Neon or Upstash (COST-GUARDRAILS.md).
- [ ] The restored production database exists. It's the 24 Oct backup (`~/nexus-full-data.sql` plus schema files), already restored and migrated to the candidate schema by Codex. Its connection URL is in `~/.nexusos-secrets/restored-db-url` (chmod 600), or reachable on a local Docker network (`DOCKER_NETWORK`).
- [ ] Docker running locally. `~/.nexusos-backups/` will hold dumps with user data (password hashes, emails). Keep it local and encrypted (FileVault), and delete it after the rollback window.

## 1. Provision (owner)

1. **Neon: done.** Project `nexusos-production`, `aws-eu-central-1`, PostgreSQL 18, database `neondb`, Free, no card. From the console (Connect, **pooling off**), copy the **direct** connection string (host without `-pooler`) into `~/.nexusos-secrets/neon-target-db-url`.
2. **Upstash: done.** `nexusos-ratelimit`, Frankfurt, TLS on, eviction off, Free. Copy the **TCP** URL `rediss://default:TOKEN@ENDPOINT:PORT` (not the REST URL) for step 3. Never add a card: it switches the account's databases to pay-as-you-go.
3. **Render:** New → Blueprint → this repo, branch `main`, path `render.yaml`. Render prompts for the `sync: false` values:
   - `DATABASE_URL`: the Neon direct string
   - `REDIS_URL`: the Upstash `rediss://` URL
   - `SECRET_KEY`: new random value
   - `OPENAI_API_KEY`, `RESEND_API_KEY`, `SENTRY_DSN`, `EMAIL_FROM`

   Because `autoDeployTrigger` is off, check whether the Blueprint's first creation deploys immediately. If it does, that deploy hits the **empty** Neon database (`MIGRATE_ON_START` creates the schema and seed). That's harmless only if step 2 then uses `--replace`, so prefer importing data first (step 2) and creating the Blueprint afterwards.
4. Blueprint → Settings → **Auto Sync: No**.
5. Existing Render service (`nexusos-1-sngr`): the Blueprint creates a **new** service `nexusos-api`. Render appends a suffix on a name collision; it never adopts the old service. Leave the old service untouched until step 6.

## 2. Import production data into Neon (do not run without the owner)

Source: the PG 16 rehearsal artifact `oct24-pg16.pgdump`: 40 tables, 3,819 rows, 144 FKs, Alembic `c4e8f1a2b3d6`; sha256 recorded in the shared source of truth. Target: Neon **direct** endpoint.

- Restore with `pg_restore --no-owner --no-privileges --exit-on-error`.
- Then run `alembic upgrade head` over the direct endpoint.
- Acceptance: 44 tables, 157 FKs, 18 users and 18 companies.
- **Never load `oct24-data.sql` with plain `psql -f`.** It silently drops 9 tables because of FK ordering.

| # | Step | Command | Pass condition |
|---|---|---|---|
| D1 | Dump the restored DB | `SOURCE_DATABASE_URL_FILE=~/.nexusos-secrets/restored-db-url backup/pg-backup.sh --label restored` (add `DOCKER_NETWORK=<net>` if it's a local container) | `backup OK`; `meta.env` shows the users/companies counts you expect and `alembic_revision` = release head |
| D2 | Prove the dump | `backup/pg-restore-test.sh ~/.nexusos-backups/restored-<ts>` (builds the image from this checkout) | `failed=0`, including the migration rehearsal and `alembic check` |
| D3 | Restore into Neon | `TARGET_DATABASE_URL_FILE=~/.nexusos-secrets/neon-target-db-url backup/pg-restore-into.sh ~/.nexusos-backups/restored-<ts> --target neon --confirm neon` | "row counts match (N tables)"; alembic revision and users/companies equal D1; the sha256 check passes (the script refuses a mismatched dump) |
| D4 | Verify independently | `SOURCE_DATABASE_URL_FILE=~/.nexusos-secrets/neon-target-db-url backup/pg-backup.sh --label neon-after-import`, then `diff ~/.nexusos-backups/restored-<ts>/rowcounts.txt ~/.nexusos-backups/neon-after-import-<ts>/rowcounts.txt` | no diff |
| D5 | Clean up | `rm ~/.nexusos-secrets/neon-target-db-url` once Render holds `DATABASE_URL` | - |

Notes:
- `pg_dump`/`pg_restore` must use the direct endpoint (Neon: "Always use a direct connection for `pg_dump`").
- Neon's URL already carries `sslmode=require`. The scripts add it when it's missing.
- If D3 reports a non-empty target (a Blueprint deploy already migrated the empty DB), re-run with `--replace`. It takes a safety dump first.

## 3. Deploy

1. Render → `nexusos-api` → **Manual Deploy** → latest commit of `main`.
2. Deploy log must show:
   - `start: alembic upgrade head`, with no `Running upgrade` lines (the data is already at head);
   - `start: python -m app.db.seed`, `permissions: 0 created` (or the expected number for a newer release);
   - `Uvicorn running on http://0.0.0.0:10000`;
   - no `Refusing to start with insecure production configuration`;
   - the health check passes.
3. If the migration fails, the start command exits non-zero, the port never opens, and Render cancels the deploy within 15 minutes, keeping the previous one (verified locally: exit code 1, port closed, transaction rolled back). Read the log and stop.

## 4. Acceptance (staging-like checks on the new service before cutover, then production)

Run against `https://nexusos-api(-xxxx).onrender.com` (and later the custom domain).

| # | Check | Command | Pass |
|---|---|---|---|
| A1 | Smoke, headers, CORS | `acceptance/acceptance.sh https://<api>` (**no** `--tenants` on production data) | all PASS: health 200, ready 200, HSTS, nosniff, DENY, X-Request-ID, both CORS origins 200, foreign 400, `/auth/me` 401, invalid login 401 |
| A2 | Rate limiter + SEC-001 A/B | `sec001_blackbox.sh https://<api>` | A: 11th = 429 (Upstash reachable); B: spoofed XFF still 429 |
| A3 | SEC-001 C | `exhaust` from the laptop, `probe` from a phone hotspot within 60 s | record 429 (shared bucket) or 401 (SEC-001.md) |
| A4 | Refresh race | `ACCEPT_SLUG=… ACCEPT_EMAIL=… ACCEPT_PASSWORD_FILE=~/.nexusos-secrets/accept-pw python3 acceptance/refresh_race_http.py https://<api>` | PASS |
| A5 | Real user | a known user logs in | 200, sees only their company's data |
| A6 | Cold start | wait more than 15 min idle, then `time curl -s -o /dev/null -w '%{http_code}' https://<api>/api/v1/ready` | 200; record the time (expect about 1–2 min: Render spin-up plus app boot plus Neon wake) |
| A7 | Memory | Render → Metrics after A1–A5 | well under 512 MB (local peak 221 MiB) |
| A8 | Logs | Render logs | no `rate_limit.backend_unavailable`, no 5xx |
| A9 | TLS to Neon | deploy succeeded with `DB_SSL_MODE=verify-full` | if it fails on certificate verification, set `require`, redeploy, record a finding |

## 5. Cutover

1. Vercel → `nexus-os` → Settings → Environment Variables → Production `VITE_API_BASE_URL=https://<new api>/api/v1` → **Redeploy** production (the value is compiled in).
2. Check the bundle: `curl -s https://nexuops.com/assets/index-*.js | grep -o 'https://[^"]*/api/v1'` shows the new host.
3. Browser: log in on `https://nexuops.com` and `https://nexus-os-omega-two.vercel.app`; dashboard, CRM, invoices, logout. No CORS errors in DevTools.
4. Custom API domain (optional): add it in Render, Cloudflare record **DNS only** (SEC-001.md), wait for the certificate, update `VITE_API_BASE_URL`, redeploy Vercel, re-run A1.
5. Stripe stays disabled (`STRIPE_*_ENABLED=false`).
6. Monitor 2 h: `/api/v1/ready` every 5 min; re-run A1 at +1 h and +24 h.

## 6. Backups (steady state)

Neon free has 6 hours of history and 1 manual snapshot (DATA-STORES.md). That isn't a backup. Weekly, and before every release with a migration:

```
SOURCE_DATABASE_URL_FILE=~/.nexusos-secrets/neon-db-url backup/pg-backup.sh --label neon
backup/pg-restore-test.sh ~/.nexusos-backups/neon-<ts>
```

Keep the last 4 passing dumps, encrypted, off the laptop. The Neon URL file is created only for the backup and deleted afterwards.

## 7. Rollback

Window: 72 hours after cutover.

- **R1, code (minutes):** Render → `nexusos-api` → Rollbacks → one of the two previous deploys (free plan: "only to the two most recent previous deploys"). Migrations in this release are additive (the latest, `d7e8f9a0b1c2`, only adds indexes). Check `alembic history` before relying on R1 across a migration.
- **R2, frontend (minutes):** Vercel → Deployments → promote the previous production deployment. Note: the old Render service's database expired on 22 Nov, so the previous API is broken. R2 only makes sense back to another working API.
- **R3, data:** freeze writes (suspend `nexusos-api`), then restore the last verified dump into Neon:
  - `pg-restore-into.sh <dir> --target neon --confirm neon --replace` (safety dump first);
  - or use Neon's 6-hour history: restore a branch to a point in time, an owner action in the console.
  - Then redeploy and run A1–A5.
- **Bad configuration:** fix the variable on the Environment page and redeploy. A production config error never becomes healthy, so Render keeps the previous deploy.

## 8. Decommission the old Render service (owner approval required)

After 7 days without rollback: suspend, then delete `nexusos-1-sngr` and the expired `nexusos-db` (if still listed). Remove `*.onrender.com` references to the old host from Vercel and docs.

## 9. Open items

- `MIGRATE_ON_START=true` adds about 20 s to every wake at 0.1 CPU (LIMITATIONS.md). Optionally keep it `false` between releases and set it `true` only for a release with a migration. Owner trade-off.
- Whether the first Blueprint creation deploys despite `autoDeployTrigger: "off"` isn't documented. Import data first (section 2) to make it irrelevant.
- SEC-001 shared-bucket measurement (A3) decides whether a follow-up PR is needed.

## Owner decisions, 13 Dec 2026 (supersede anything above that conflicts)

1. **Migrations are an explicit release step, never on start.**
   - `MIGRATE_ON_START=false`. Run `deploy/render-free/migrate.sh <direct-url-file> check`, then `... upgrade` from the operator's machine over the Neon **direct** host.
   - The script refuses `-pooler` hosts and secret files with loose permissions, and never prints the URL.
   - App traffic uses the **pooled** `DATABASE_URL`.
2. **Full TLS verification is mandatory.** The app refuses to start in production unless:
   - database TLS is `verify-full` (via `DB_SSL_MODE` or `?sslmode=`; an explicit weaker setting wins and is rejected);
   - `REDIS_URL` is `rediss://` and does not weaken `ssl_cert_reqs`.

   The Redis client also enables hostname checking (`ssl_check_hostname=True`), which redis-py 5 leaves off by default. There is **no `require` fallback**: a certificate failure must be fixed, not downgraded.
3. **Bounded local rate-limit fallback.** Redis may be unreachable, time out, hit a TLS error or reject a command (e.g. Upstash's "ERR max requests limit exceeded"). Then the same limit and window are enforced by an in-process counter table:
   - at most `RATE_LIMIT_FALLBACK_MAX_KEYS` (default 10,000) entries; expired windows are pruned first;
   - after that, new identities share one overflow counter per endpoint, which is also limited.

   Limits:
   - counters are per process; Render Free runs 1 instance, and N instances would allow N × limit;
   - counters reset on restart;
   - Redis is still tried first on every request.

   Tests: `tests/security/test_rate_limit_fallback.py`, which is mutation-checked.
4. **Database: Neon `nexusos-production`** (PostgreSQL 18, `neondb`), restored by Codex. **No import step remains.** The suite passes on PostgreSQL 18 (747 passed, 0 failed, before these additions).
