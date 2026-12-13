# Environment variables: NexusOS API on Render (free)

Source of truth for names and defaults: `backend/app/core/config.py` (plus `PORT`, `MIGRATE_ON_START`, `SEED_ON_START`, `WEB_CONCURRENCY`, read by `backend/bin/start`). The Blueprint (`/render.yaml`) sets every row marked **yaml**.

Rules:
- **Secret** rows are `sync: false` in the Blueprint. Render prompts for them once, when the Blueprint is created, and ignores them on later syncs ("Render prompts you for these values only during the initial Blueprint creation", https://render.com/docs/blueprint-spec). Later changes go through the service's **Environment** page.
- Never paste a secret into chat, a ticket, a commit or a shell command line.
- With `ENVIRONMENT=production`, `validate_production_config` refuses to start on: `DEBUG=true`, a known placeholder `SECRET_KEY`, empty or `*` CORS, `http://` CORS origins, or `TRUSTED_PROXY_MODE=static` with no networks. The deploy then never becomes healthy and Render keeps the previous one.

## Runtime and start-up

| Variable | Production value | Secret | Set by | Notes |
|---|---|---|---|---|
| `ENVIRONMENT` | `production` | no | yaml | Turns on the production config checks. |
| `DEBUG` | unset (`false`) | no | default | Must stay false. |
| `PORT` | unset | no | Render | Render injects `10000` ("The default value of `PORT` is `10000` for all Render web services", https://render.com/docs/web-services). `bin/start` binds `0.0.0.0:$PORT`. |
| `MIGRATE_ON_START` | `true` | no | yaml | `alembic upgrade head` before uvicorn starts. Free web services have no pre-deploy command. A failed migration exits non-zero and the port never opens (verified). |
| `SEED_ON_START` | unset (= `MIGRATE_ON_START`) | no | default | Idempotent seed (permissions and system-role grants). Verified: second run creates 0. |
| `WEB_CONCURRENCY` | `1` | no | yaml | One uvicorn worker. Peak RSS 218–221 MiB of 512 MB with one worker (LIMITATIONS.md). |
| `APP_NAME`, `API_V1_PREFIX` | defaults | no | default | Don't change `API_V1_PREFIX`: the health check path depends on it. |

## Security and auth

| Variable | Production value | Secret | Set by | Notes |
|---|---|---|---|---|
| `SECRET_KEY` | 48+ random bytes, e.g. `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` | **yes** | yaml (`sync: false`) | Signs JWTs. Changing it signs everyone out. Min 32 chars. |
| `JWT_ALGORITHM` | `HS256` (default) | no | default | |
| `JWT_ISSUER` | `nexusos` | no | yaml | Written into every token and required on decode. |
| `JWT_AUDIENCE` | `nexusos-api` | no | yaml | Use a different value on staging (`nexusos-api-staging`), so staging tokens never work in production. |
| `JWT_LEGACY_CLAIMLESS_UNTIL` | unset, **or** deploy time + `REFRESH_TOKEN_EXPIRE_DAYS` (ISO 8601 UTC, e.g. `2027-01-12T12:00:00Z`) | no | dashboard, by hand | Until this instant a correctly signed token with **neither** `iss` nor `aud` is still accepted. Set it only when restoring a database whose users hold sessions issued before issuer/audience existed and you don't want to sign them out. Unset = strict. Verified locally: claimless token 401 when unset, 200 inside the window; a token with a wrong `iss`/`aud` is never accepted (test suite). Remove it after the date passes. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` (default) | no | default | |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `30` (default) | no | default | |
| `HSTS_ENABLED` | `true` | no | yaml | Render terminates TLS and "automatically redirects all `HTTP` requests to `HTTPS`" (https://render.com/docs/tls). With `TRUSTED_PROXY_MODE=none` the app sees `http`, so HSTS is enabled explicitly. Header: `max-age=63072000; includeSubDomains`. |
| `TRUSTED_PROXY_MODE` | `none` | no | yaml | SEC-001, see SEC-001.md. Render documents no inbound proxy CIDR. |
| `TRUSTED_PROXY_NETWORKS` | unset (`[]`) | no | default | Only read with `static`. A `/0` entry is rejected at start-up. |
| `PROXY_DIAGNOSTICS_ENABLED`, `PROXY_DIAGNOSTICS_TOKEN` | unset | token: yes | never in production | Config only; this branch has no diagnostics route. |
| `CORS_ORIGINS` | `["https://nexuops.com","https://nexus-os-omega-two.vercel.app"]` | no | yaml | JSON list. Verified: both preflights 200 with the origin echoed, a foreign origin 400. |
| `FRONTEND_URL` | `https://nexuops.com` | no | yaml | Base for links in emails. |
| `RATE_LIMIT_ENABLED` | unset (`true`) | no | default | Only the test suite disables it. |
| `RATE_LIMIT_PER_MINUTE` | `120` (default) | no | default | Default for limited routes. Login is fixed at 10/min per resolved client IP. |

## Data stores (approved design: DATA-STORES.md)

| Variable | Production value | Secret | Set by | Notes |
|---|---|---|---|---|
| `DATABASE_URL` | Neon project `nexusos-production`, database `neondb`, **direct** (non-`-pooler`) connection string: `postgresql://USER:PASSWORD@ep-….eu-central-1.aws.neon.tech/DB?sslmode=require&channel_binding=require` | **yes** | yaml (`sync: false`) | Paste Neon's string as given. The app rewrites `postgresql://` to `postgresql+asyncpg://`, strips `sslmode`/`channel_binding`, and passes TLS to asyncpg (`app/db/engine_options.py`). The same URL is used by `MIGRATE_ON_START` (Alembic). Neon recommends the direct host for migrations and `CREATE INDEX CONCURRENTLY`. |
| `DB_SSL_MODE` | `verify-full` | no | yaml | Overrides the URL's `sslmode`. Fallback if Neon's certificate doesn't verify on first deploy: `require`, recorded as a finding. |
| `PGSSLROOTCERT` | `/etc/ssl/certs/ca-certificates.crt` | no | yaml | asyncpg's CA file for `verify-*`. Without it asyncpg looks for `~/.postgresql/root.crt`, which the image doesn't have (verified: fails). |
| `DB_POOL_MODE` | `pgbouncer_transaction` | no | yaml | The app's `DATABASE_URL` is the Neon `-pooler` host. `bin/start` forces `direct` for migrations and seed. |
| `MIGRATION_DATABASE_URL` | (not set on Render) | | | Superseded: migrations run via `migrate.sh` from the operator's machine. `bin/start` still honours it if `MIGRATE_ON_START=true` is ever used. |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `5` | no | yaml | At most 10 connections; a 0.25 CU Neon compute allows 112. |
| `DB_ECHO` | unset (`false`) | no | default | Would log SQL. |
| `REDIS_URL` | Upstash `nexusos-ratelimit` **TCP** connection string: `rediss://default:TOKEN@ENDPOINT:PORT` | **yes** (contains the token) | yaml (`sync: false`) | Upstash TLS is always on, so use `rediss://`, not `redis://`. Not the REST URL/token. |
| `REDIS_CONNECT_TIMEOUT_SECONDS` / `REDIS_SOCKET_TIMEOUT_SECONDS` | `2` / `2` | no | yaml | The default 1 s can be too short for a TLS handshake across the internet, and a timeout silently fails open. |

## Integrations

| Variable | Production value | Secret | Set by | Notes |
|---|---|---|---|---|
| `OPENAI_API_KEY` | owner's key, or empty to disable the assistant | **yes** | yaml (`sync: false`) | |
| `OPENAI_MODEL`, `AI_MAX_TOOL_ITERATIONS`, `AI_MAX_HISTORY_MESSAGES`, `AI_REQUEST_TIMEOUT_SECONDS`, `AI_MAX_INPUT_CHARS` | defaults (`gpt-4o-mini`, 5, 20, 60, 16000) | no | default | |
| `RESEND_API_KEY` | owner's key | **yes** | yaml (`sync: false`) | Resend is an HTTPS API. Free web services can't use SMTP ports 25/465/587 (https://render.com/docs/free), so don't switch to SMTP. |
| `EMAIL_FROM` | the Resend-verified sender address | no | yaml (`sync: false`, owner-specific) | Default `no-reply@example.com` must not reach production. |
| `SENTRY_DSN` | owner's DSN or empty | treat as secret | yaml (`sync: false`) | |
| `STRIPE_TENANT_PAYMENTS_ENABLED`, `STRIPE_BILLING_ENABLED` | `false` | no | yaml | Fail-closed. Enabling them is a separate owner decision. |
| `STRIPE_PLATFORM_SECRET_KEY`, `STRIPE_PLATFORM_WEBHOOK_SECRET`, `STRIPE_CONNECT_WEBHOOK_SECRET` | unset until Stripe is enabled | **yes** | dashboard | |
| `STRIPE_PLATFORM_PUBLISHABLE_KEY`, `STRIPE_API_VERSION`, `STRIPE_HTTP_TIMEOUT_SECONDS`, `STRIPE_PRICE_STARTER`/`_PRO`/`_ENTERPRISE`, `PAYMENTS_IDEMPOTENCY_TTL_HOURS` | unset / defaults | no | dashboard | |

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
