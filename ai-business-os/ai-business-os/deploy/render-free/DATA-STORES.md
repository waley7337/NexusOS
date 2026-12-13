# Data stores: Neon Free (PostgreSQL) and Upstash Free (Redis)

**Status: APPROVED by the owner on 2026-12-13. Resources exist (created by the owner):**
- Neon project **`nexusos-production`**: AWS `eu-central-1` (Frankfurt), PostgreSQL **18**, database **`neondb`** (restored by Codex, 13 Dec; independently verified: 44 tables, 4,170 rows, 157/157 FKs, Alembic `d7e8f9a0b1c2`), Free plan, no card.
- Upstash Redis **`nexusos-ratelimit`**: Frankfurt, TLS on, **eviction off**, Free plan.

This branch was prepared and verified **without connecting to either**: their connection strings weren't available. All evidence below comes from local PostgreSQL 16 and Redis 7 containers.

Architecture: Render Free (API) → Neon Free, EU Frankfurt (database) and Upstash Free (Redis, rate limiter only). Vercel serves the frontends. Total EUR 0.

Why not Render's own stores: Render free Postgres "expire[s] 30 days after creation" and is deleted 14 days later with no backups. The old `nexusos-db` expired on 22 Nov 2026 and could not be recovered (LIMITATIONS.md). Render Key Value would work but isn't needed.

Docs checked 2026-12-13:
- [N1] https://neon.com/docs/introduction/plans
- [N2] https://neon.com/pricing
- [N3] https://neon.com/docs/introduction/scale-to-zero
- [N4] https://neon.com/docs/connect/connection-pooling
- [N5] https://neon.com/docs/connect/connect-securely
- [N6] https://neon.com/docs/introduction/regions
- [U1] https://upstash.com/pricing/redis
- [U2] https://upstash.com/docs/redis/overall/pricing
- [U3] https://upstash.com/docs/redis/troubleshooting/max_requests_limit
- [U4] https://upstash.com/docs/redis/howto/connectclient
- [U5] https://upstash.com/docs/redis/features/security
- [U6] https://upstash.com/docs/redis/troubleshooting/max_concurrent_connections

---

## Neon Free

### Limits and what happens at each

| Item | Neon Free | At the limit | Source |
|---|---|---|---|
| Permanence | "The Free plan is permanent (not a trial); no credit card required." "Neon doesn't pause Free projects for inactivity" | - | [N2] |
| Storage | "1 GB/project, 20 GB account total" | operations that increase storage ("inserts, updates, and deletes") "fail". "None of these limits delete your data." | [N1] |
| Compute | "100 CU-hours/project/month (enough to run a 0.25 CU compute in a project for 400 hours/month)"; autoscaling "Up to 2 CU (8 GB RAM)" | "that project's compute is suspended until the next billing period or until you upgrade". Connections fail with SQLSTATE `53000`. | [N1] |
| Egress | "5 GB per project included" | compute suspended, HTTP requests return 402 | [N1] |
| Connections | 0.25 CU: `max_connections` 112. Pooler: `max_client_conn` 10,000; `default_pool_size` 90% of `max_connections` | new connections refused | [N4] |
| Scale to zero | "After 5 min"; "Free: 5 min inactivity; cannot disable"; reactivates "within a few hundred milliseconds" | - | [N1], [N3] |
| Branches | 10 per project | branch creation fails | [N1] |
| History | "6 hours, up to 1 GB of changes"; 1 manual snapshot | - | [N1] |
| Region | "AWS Europe (Frankfurt): `aws-eu-central-1`"; "You cannot change the region for an existing project." | - | [N6] |

**Charges:** none possible while no card is on the Neon account. The free plan needs none [N2], and every limit suspends or blocks; none bills. Upgrading is a deliberate action that needs a payment method. Keep the account card-free (COST-GUARDRAILS.md).

Fit: the local acceptance database is 44 tables and 12 MB on disk, mostly schema overhead; its dump is 208 KB. Check the size of the 24 Oct production backup before import (RUNBOOK.md). At 0.25 CU, 100 CU-hours is 400 awake hours. With scale-to-zero after 5 idle minutes, and the API itself sleeping after 15 idle minutes on Render, a low-traffic API stays inside it. An API busy around the clock would not (744 h × 0.25 CU = 186 CU-hours). Watch it monthly.

### Endpoint decision (owner, 13 Dec): POOLED for app traffic, DIRECT for schema changes

- `DATABASE_URL` is the `-pooler` host, with `DB_POOL_MODE=pgbouncer_transaction`.
- `MIGRATION_DATABASE_URL` is the direct host. `bin/start` runs `alembic upgrade head` and the seed with it, and with `DB_POOL_MODE=direct`.
- **Verified locally:** PG 16 behind PgBouncer in transaction mode with `max_prepared_statements=0` (the strictest case).
  - All 13 migrations ran over the direct connection, including `CREATE INDEX CONCURRENTLY`; every index is valid.
  - `/ready` returned 200.
  - 30 concurrent registrations through the pooler: 30× 201, and 0 prepared-statement errors.

The earlier single-direct-URL analysis below is kept for the record; its fallback table is the evidence that pooled app traffic is safe.

#### Superseded: DIRECT endpoint, one URL

Neon has a **direct** host (`ep-…`) and a **pooled** host (`ep-…-pooler`): "Neon uses PgBouncer in transaction mode (`pool_mode=transaction`)". The pooled host doesn't support session `SET`/`RESET`, `LISTEN`/`NOTIFY`, SQL-level `PREPARE`, or session advisory locks. It does support protocol-level prepared statements (PgBouncer ≥ 1.22). Neon: "Use a direct connection for: Schema migrations; `pg_dump` / `pg_restore` and backups; … `CREATE INDEX CONCURRENTLY`" [N4].

The evidence that decides it:
1. **Migrations need what the pooler is worst at.** Revision `d7e8f9a0b1c2` builds four indexes with `CREATE INDEX CONCURRENTLY` inside `op.get_context().autocommit_block()`. That's on Neon's direct-only list.
2. **Alembic itself would survive the pooler.** It runs the migrations in one transaction (`transactional DDL`; `transaction_per_migration` isn't set). It uses no advisory locks: grepping alembic 1.14.1 and this repo's `migrations/` and `app/` for `advisory` finds nothing. Locally, `alembic upgrade head` (all revisions, including the `CONCURRENTLY` one) passed through PgBouncer 1.26.1 in transaction mode with `DB_POOL_MODE=pgbouncer_transaction`. The negative control failed: with `direct` mode and `max_prepared_statements=0` it hit `DuplicatePreparedStatementError`.
3. **The app doesn't need a pooler.** One Render instance with `DB_POOL_SIZE=5` + `DB_MAX_OVERFLOW=5` opens at most 10 connections. A 0.25 CU compute allows 112.
4. **One URL is simpler and safer.** `MIGRATE_ON_START` runs Alembic in the same container with the same `DATABASE_URL`. Pointing that at the direct host follows Neon's migration advice without a second secret. A separate `MIGRATION_DATABASE_URL` isn't justified: it would only matter if the app had to use the pooler, and it doesn't.

Fallback (documented, tested, not configured): the `-pooler` host with `DB_POOL_MODE=pgbouncer_transaction`. Local evidence, PgBouncer 1.26.1, transaction mode, 3 server connections:

| Pooler `max_prepared_statements` | `DB_POOL_MODE` | 40×25 concurrent sessions | `alembic upgrade head` | App smoke tests |
|---|---|---|---|---|
| 0 | `direct` | **815/1000 failed** (`… does not exist` / `already exists` / protocol violation) | **failed** once (`DuplicatePreparedStatementError`), passed once | **23 failed, 2 errors, 7 passed** |
| 0 | `pgbouncer_transaction` | 1000/1000 OK | OK, seed OK twice | 111/111 passed |
| 200 | `direct` | 1000/1000 OK | OK | - |
| 200 | `pgbouncer_transaction` | 1000/1000 OK | - | - |

So `pgbouncer_transaction` is required on a pooler without protocol-level prepared-statement support, and harmless on one with it. Neon's pooler has it (≥ 1.22), but its exact setting isn't published. If the pooled host is ever used, set `pgbouncer_transaction`, and migrations still work through it (row 2).

### TLS

Neon's strings end in `?sslmode=require&channel_binding=require`. Neon "recommends that you always use `verify-full`" [N5].
- `app/db/engine_options.py` strips `sslmode` and `channel_binding` from the URL. It passes the mode to asyncpg as `ssl=`. `channel_binding` has no asyncpg equivalent; Neon calls channel binding "optional". `DB_SSL_MODE` overrides the URL.
- **Production: `DB_SSL_MODE=verify-full`, `PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt`.** asyncpg otherwise looks for `~/.postgresql/root.crt`, which the non-root image doesn't have.

Verified locally, Postgres 16 with TLS required in `pg_hba`:

| Setting | Result |
|---|---|
| URL `…?sslmode=require&channel_binding=require` | connected, TLS 1.3 |
| Same URL with the code before this branch (URL passed straight to asyncpg) | `TypeError: connect() got an unexpected keyword argument 'sslmode'` |
| `DB_SSL_MODE=require`, bare URL | connected, TLS 1.3 |
| `DB_SSL_MODE=disable` | refused by the server (`no encryption`) |
| `verify-full`, no `PGSSLROOTCERT` | fails: `root certificate file "/home/app/.postgresql/root.crt" does not exist` |
| `verify-full`, `PGSSLROOTCERT` = a bundle (system CAs + the test CA), Neon-style URL suffix | connected, TLS 1.3 |
| `verify-full`, `PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt`, self-signed server | **rejected** (`self-signed certificate`), so verification is real |

Not verifiable locally: Neon's real certificate against the image's system CA bundle. If `verify-full` fails on first deploy, fall back to `DB_SSL_MODE=require` (encrypted, not identity-checked) and record it as a finding.

### Cold starts and timeouts

The worst case is a request that wakes both: Render spin-up ("about one minute", https://render.com/docs/free) plus app boot (19–54 s at 0.1 CPU, LIMITATIONS.md), then Neon's wake ("a few hundred milliseconds" [N3]) on the first query.
- Render's health check is `/api/v1/health`, which touches neither database nor Redis. Neon's wake can't fail a deploy or a health check, and health checks don't keep Neon awake.
- Neon suspending drops pooled connections. `pool_pre_ping=True` (`app/db/session.py`) detects and replaces them. Verified locally: after a Postgres restart the next `/api/v1/ready` was 200 in 54 ms. A 3-second stall (Postgres container paused mid-request, simulating a wake) gave 200 in 3.1 s.
- Timeouts: asyncpg's connect timeout (60 s default) is far above a few hundred ms. No setting change is needed. With `MIGRATE_ON_START`, the migration check is the first query after a wake, so it absorbs Neon's wake before uvicorn opens the port.
- `/api/v1/ready` returns 500 while the database is unreachable, including during a Neon compute suspension at the CU-hour limit. Use it in monitoring, not as Render's health check.

---

## Upstash Free (Redis)

### Limits

| Item | Upstash Free | Source |
|---|---|---|
| Commands | "500K commands per month" | [U1], [U2] |
| Throughput | 10,000 commands/s | [U1] |
| Data | 250 MB on the pricing card; the comparison table says 256 MB | [U1] |
| Bandwidth | 10 GB/month | [U1], [U2] |
| Databases | 1 | [U1] |
| Not counted | "Operational commands like AUTH, HELLO, SELECT, COMMAND, CONFIG, INFO, PING, RESET, and QUIT are not charged." | [U2] |
| Over the command limit | Commands fail with "ERR max requests limit exceeded." The docs don't say when the block lifts (presumably the next month). | [U3] |
| Connections | A limit exists ("ERR max concurrent connections exceeded"); the free value isn't published. | [U6] |
| TLS | "TLS is enabled by default for all Upstash Redis databases. It's not possible to disable it." URL `rediss://default:YOUR_TOKEN@YOUR_ENDPOINT:YOUR_PORT` | [U4], [U5] |
| Pay-as-you-go | "Once you enter your credit card, your database will be upgraded to the pay-as-you-go plan and limits will be updated." | [U2] |

**Charges:** pay-as-you-go starts only when a credit card is entered [U2]. Without a card the free limits are hard: commands fail, nothing is billed. Keep the account card-free. The docs don't say outright whether signing up asks for a card.

Region: `nexusos-ratelimit` is in Frankfurt, next to the Render Frankfurt service.

Eviction off on `nexusos-ratelimit`: correct for counters. Every key carries a 60 s TTL, so the data set stays tiny: one key per active client IP per limited route, each well under 100 bytes, versus 250 MB. If memory ever filled, writes would fail and the limiter would fail open (below) rather than silently evicting live counters.

### Commands per request (measured)

Redis `MONITOR` on a local TLS Redis with a password, as Upstash uses, while the app served 5 failed logins plus `/health` and `/ready`:

```
AUTH    x1   (once per new connection; not charged by Upstash)
INCRBY  x5   (one per rate-limited request)
EXPIRE  x1   (first request per client per 60 s window)
```

- No `CLIENT SETINFO`: `lib_name=None`/`lib_version=None` (commit "configurable rate-limiter timeouts; skip CLIENT SETINFO").
- `/health`, `/ready` and every non-auth route: **0 commands**. Only login, register, forgot-password, reset-password and refresh are limited.
- Cost: 1 command per limited request, plus 1 per client per minute window, so at most 2 per request.
### Command budget against 500,000 commands a month

Per rate-limited request: 1 `INCRBY`, plus 1 `EXPIRE` when it starts a new 60 s window for that client and route. `AUTH` isn't charged. Nothing else touches Redis.

| Traffic pattern | Commands per limited request | Limited requests that fit in 500K/month | Per day (30 days) |
|---|---|---|---|
| Worst case: every request starts a new window (each from a different client/minute) | 2 | 250,000 | ~8,300 |
| Typical login: a user tries 1–2 times in one window | 1.5–2 | 250,000–333,000 | 8,300–11,100 |
| Bursts from one client (e.g. a refresh storm) | ~1 | ~500,000 | ~16,600 |

What uses the budget: logins, registrations, forgot/reset password, and token refreshes. Refresh is the one regular caller: the frontend refreshes when the 15-minute access token expires. Example sizing: 50 active users × 8 h/day × 4 refreshes/h × 30 days = 48,000 refreshes, plus about 100 logins/day (3,000/month). At ≤2 commands each that's about **102,000 commands a month, roughly 20% of the quota**. The quota is reached only at about 5× that activity, or under a deliberate flood.

A flood is also the case to plan for: someone sending ~8,300+ limited requests a day from rotating clients could use up the month's quota. After that, Upstash answers "ERR max requests limit exceeded" and the limiter fails open (below) until the quota resets: logins keep working, but brute-force throttling is off. Watch "Commands this month" in the Upstash console (COST-GUARDRAILS.md). Over 250K by mid-month is a signal to investigate.

### Fail-open (existing, documented behaviour)

`app/core/rate_limit.py` catches every `RedisError` and allows the request, logging `rate_limit.backend_unavailable`. That's a deliberate trade-off documented in the module: a Redis outage must not become a login outage. Verified locally:

| Scenario | 11 failed logins | Log |
|---|---|---|
| Upstash-style `rediss://default:…` (TLS + password), healthy | `401 ×10, 429` | - |
| Render-internal-style `redis://red-…:6379`, healthy | `401 ×10, 429` | - |
| Redis stopped (unreachable) | `401 ×11` (fail open), `/health` 200, `/ready` 200 | 11× `rate_limit.backend_unavailable` |
| Redis replies with an error to `INCRBY` (ACL denial, standing in for "ERR max requests limit exceeded"; both are `ResponseError`, a `RedisError`) | `401 ×11` (fail open) | 11× warning |
| `rediss://` with an untrusted certificate | `401 ×11` (fail open) | warning |
| Redis restarted (data lost) | limiter recovers by itself: `401 ×10, 429` | - |

Safety of failing open: authentication still runs on every request (no bypass). Only the brute-force throttle is lost while Redis is unavailable. The `rate_limit.backend_unavailable` warning is the signal. Check for it in Render logs after deploy, and if the Upstash quota is exhausted.

`REDIS_CONNECT_TIMEOUT_SECONDS=2` and `REDIS_SOCKET_TIMEOUT_SECONDS=2` (`render.yaml`): a TLS handshake across the internet can exceed the 1 s default, and a timeout fails open silently. The first `rediss://` connection after boot passed locally with 2 s.

`/api/v1/ready` checks only the database, not Redis. A Redis outage doesn't take the API out of service, consistent with fail-open.
