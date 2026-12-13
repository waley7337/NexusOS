# Render free tier: limitations that affect NexusOS

Architecture (approved by the owner 2026-12-13): the API runs on a Render free web service; the database is Neon Free and Redis is Upstash Free (DATA-STORES.md). Render Postgres and Render Key Value are documented below only to record why they were ruled out.

All quotes are from Render's official documentation, **checked 2026-12-13**. Free-tier terms change; re-check these pages before relying on a number.

Main sources:
- [F] https://render.com/docs/free
- [C] https://render.com/docs/compute-plans
- [P] https://render.com/pricing
- [B] https://render.com/docs/blueprint-spec
- [KV] https://render.com/docs/key-value
- [BW] https://render.com/docs/outbound-bandwidth
- [H] https://render.com/docs/health-checks
- [D] https://render.com/docs/deploys

## Web service (free instance)

| Fact | Quote | Source |
|---|---|---|
| Size | "0.1 CPU / 512 MB / `free`" | [C]; also "Free … $0/month 512 MB RAM" [P] |
| Instance hours | "Render grants 750 Free instance hours to each workspace per calendar month". "spun-down services don't consume Free instance hours". "remaining hours don't roll over" | [F] |
| Hours exhausted | "If you consume all of your Free instance hours during a given month, Render suspends all of your Free web services until the start of the next month." | [F] |
| Spin-down | "Render spins down a Free web service that goes 15 minutes without receiving any inbound traffic." | [F] |
| Cold start | "This process takes about one minute. Render displays a loading page to connecting browsers while a service is spinning up." | [F] |
| Restarts | "Render might restart a Free web service at any time." | [F] |
| Not available | "Scaling beyond a single instance / Persistent disks / Edge caching / Running one-off jobs / Shell access via SSH or the Render Dashboard" | [F] |
| No pre-deploy command | "Available for paid web services, private services, and background workers." | [B] `preDeployCommand`; same in [D] |
| Private network | "Free web services can't receive private network traffic." They can send to datastores in the same region. | [F] |
| SMTP | "Free web services can't send outbound network traffic on ports 25, 465, or 587" | [F] |
| Outbound volume | "Render may suspend a Free web service that initiates an uncommonly high volume of traffic over the public internet", which includes accessing an external database. | [F] |
| Filesystem | Local changes are lost on spin-down; free services can't attach a persistent disk. | [F] |
| Rollbacks | "only to the two most recent previous deploys" | [F] |
| Health checks | HTTP check passes on 2xx/3xx "within five seconds". A new deploy that doesn't pass within 15 minutes is cancelled and Render "continues routing traffic to your service's existing instances". On a running service: 15 s of failures stops routing, 60 s restarts the instance. | [H] |
| Zero downtime | "All service types redeploy with zero downtime, unless they attach a persistent disk." | [D] |

Consequences for NexusOS:
- The schema must be migrated by the web service itself: `MIGRATE_ON_START=true` (`bin/start`).
- 750 hours cover one always-awake free service for a whole month (31 × 24 = 744 h). A **second** free web service in the same workspace (staging) shares the 750 hours. If both stay awake, all free services are suspended late in the month.
- The first request after 15 idle minutes waits for Render's spin-up plus the app's own boot (below).
- No shell: no `alembic` or seed by hand on the instance. Use `MIGRATE_ON_START`, or run against the external URL from a laptop.

## Measured on this branch (local Docker, `--memory=512m --memory-swap=512m --cpus=0.1`)

Image built from `backend/Dockerfile`: the release-candidate code (`integration/remediation-candidate-cad6a3b`) plus this branch. Postgres 16 with TLS, Redis 7. Most runs used the candidate. The final run used the rebased branch (`release/2026-12-remediation`, which adds #57) with the production-shaped configuration: Neon-style URL suffix, `DB_SSL_MODE=verify-full`, `DB_POOL_MODE=direct`, Upstash-style `rediss://default:…`, pool 5/5.

| Measurement | Result |
|---|---|
| Peak RSS of uvicorn (VmHWM) during the full acceptance flow (`acceptance.sh --tenants` 16/16 PASS, `refresh_race_http.py --register` PASS, 300-request burst) | **218 MiB** (223,408 kB) on the candidate; **221 MiB** (226,596 kB) in the final rebased run; cgroup `memory.peak` 214–216 MiB; 0 OOM kills. RSS right after boot: 149–150 MiB. |
| Cold start to `/api/v1/ready` 200, DB already at head, `MIGRATE_ON_START=false` | 19.5 s and 26.2 s (two runs); 47.3 s once |
| Same with `MIGRATE_ON_START=true` (migration check + idempotent seed on every start) | 38.1 s, 38.5 s, 41.3 s, 46.5 s; final rebased run 54.4 s |
| Fresh empty database: 13 migrations + seed + start | 32.2 s, 82.5 s (final rebased run, TLS verify-full + rediss), 96.2 s |
| Breakdown at 0.1 CPU | `import app.main` 33.5 s (1.5 s with 2 CPUs); `alembic upgrade head` at head 12.1 s; seed 17.8 s |
| SIGTERM to exit | 4.2 s, exit code 0, "Application shutdown complete" |
| Burst of 300 requests (health/ready), 10 concurrent | 0 errors, 57 req/s, p50 188 ms, p95 394 ms |
| Register (argon2 hash) | 1.3 s |

The variance is large because Docker's 0.1-CPU quota allows short bursts. Render's free instance may behave differently: re-measure after the first deploy (RUNBOOK.md, Acceptance). Total wake time on Render is Render's spin-up ("about one minute") plus roughly 20–55 s of app boot (the upper end with `MIGRATE_ON_START=true`).

`MIGRATE_ON_START=true` adds about 20 s to every wake. It's kept on because a free web service has no other place to run migrations, and the seed also syncs new permissions. If wake time matters more, set `MIGRATE_ON_START=false` between releases and turn it on only for a deploy that ships a migration (an owner trade-off, RUNBOOK.md).

## Render Postgres (free): ruled out

| Fact | Quote | Source |
|---|---|---|
| **Expiry** | "Free Render Postgres databases expire 30 days after creation. An expired Free database is inaccessible unless you upgrade it to a paid compute plan." | [F] |
| **Deletion** | "After a Free database expires, you have a grace period of 14 days to upgrade it to a paid compute plan. After the grace period, Render deletes the database (along with all of its data)." | [F] |
| No backups | "Free Render Postgres databases don't support any form of backups." Also "Render does not provide recovery capabilities for databases on the Free compute plan." (https://render.com/docs/postgresql-backups) | [F] |
| No pooler | "don't support managed connection pooling" | [F] |
| One per workspace | "Only one Free Render Postgres database can be active for any given workspace." | [F] |
| Storage | "fixed storage capacity of 1 GB" | [F] |
| Size / connections | "Free … $0/month 256 MB RAM 100 connections" | [P], [C] |
| Maintenance | may be restarted or maintained "at any time" | [F] |

**Free Render Postgres is not persistent.** It is usable for at most 30 days, then deleted with its data 14 days later unless the owner pays. The old `nexusos-db` expired on 22 Nov 2026 and could not be recovered (production symptom on 13 Dec: `/ready` 500, login 500). This is why the database moved to Neon Free, which does not expire (DATA-STORES.md).

## Render Key Value (free): not used

| Fact | Quote | Source |
|---|---|---|
| Size | "25 MB / `free` / 50 connections" | [C], [P] |
| One per workspace | "Only one Free Key Value instance can be active for any given workspace." | [F] |
| **No persistence** | "Free Key Value instances do not continually persist their state to disk. This means that whenever an instance restarts, all of its data is lost." | [F] |
| Upgrade loses data | "If you upgrade a Free Render Key Value instance to a paid compute plan, its data is lost during the upgrade process." | [F] |
| External access | "By default, newly created Key Value instances are *not* reachable at their external URL." "External connections always require authentication." Internal connections are "unauthenticated by default". | [KV] |
| Eviction | `maxmemoryPolicy` default `allkeys-lru` | [B] |

Not used: Redis is Upstash Free (DATA-STORES.md). Render Key Value would also have worked for the limiter (it only holds 60-second counters, and the limiter recovers after a restart; verified locally with the internal URL format `redis://red-…:6379`). The owner chose Upstash.

## Billing: can EUR 0 turn into a charge?

| Fact | Quote | Source |
|---|---|---|
| Free compute is free | "With Render's Free compute plans, you can spin up web services, Render Key Value instances, and Render Postgres databases at no charge." | [P] |
| Bandwidth included | Hobby: 5 GB | [BW], [P] |
| **Bandwidth overage, card on file** | "If you consume all of your outbound bandwidth during a given month, Render bills you for a supplementary amount." | [F] |
| Overage price | "$0.15 per GB for traffic sent over the public internet" | [BW] |
| Bandwidth overage, no card | "If you haven't added a payment method, Render instead suspends all of your Free services for the remainder of the month." [F]. The bandwidth FAQ words it as "spins down your workspace's services until the start of the next month" [BW]. The two pages differ in wording. | [F], [BW] |
| Build minutes | Overage is billed "(unless you've reached your spend limit)"; with no card or at the limit, "Render instead disables all new builds … your services remain active". | [F] |
| Card check | "A $1 USD transaction is performed as a credit security check … The charge is refunded" | [P] |
| Paid defaults | Omitting `plan` in a Blueprint gives a paid plan (web default `0.5c-512mb`, Postgres `0.1c-256mb`, Key Value `256mb`). | [B] |

So **yes, a card on file can cause charges** even when every service is free: outbound bandwidth beyond 5 GB/month, and build minutes beyond the included amount unless a spend limit stops them. Any resource created without `plan: free` is also billed. COST-GUARDRAILS.md lists the checks.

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
