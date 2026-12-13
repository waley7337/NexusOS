# Railway environment variables: NexusOS backend

This lists every variable the backend reads. The source is `backend/app/core/config.py`, as on the release candidate `integration/remediation-all` (main + PRs #45–#54). Nothing else in `app/` or `migrations/` reads the process environment.

Set these on the **backend** service. Use Railway "sealed" variables for anything marked **secret**. No real values appear in this repository. Generate secrets locally and paste them straight into the Railway dashboard. Never put them in chat, commits or tickets.

Reference syntax: `${{SERVICE.VAR}}` (https://docs.railway.com/variables). The examples assume the database services keep their template names, `Postgres` and `Redis`.

## Platform and runtime

| Variable | Railway value | Secret | Notes |
|---|---|---|---|
| `PORT` | *(injected by Railway)* | no | Don't set it. The start command binds `0.0.0.0:$PORT` (https://docs.railway.com/reference/healthchecks: "Railway will inject a PORT environment variable"). |
| `PREDEPLOY_SEED` | `true` (default) | no | `bin/predeploy` runs `python -m app.db.seed` after migrations. The seed is idempotent. |
| `FORWARDED_ALLOW_IPS` | **must not be set** | - | uvicorn runs with `--no-proxy-headers`. IP trust lives only in the app (SEC-001.md). |

## Application

| Variable | Production value | Secret | Notes |
|---|---|---|---|
| `ENVIRONMENT` | `production` | no | Turns on `validate_production_config` (refuses DEBUG, weak SECRET_KEY, `*`/http CORS, static proxy mode with no networks). Staging: `staging`. |
| `DEBUG` | `false` | no | |
| `APP_NAME` | *(default `AI Business OS`)* | no | |
| `API_V1_PREFIX` | *(default `/api/v1`)* | no | The frontend and the healthcheck path depend on it. Don't change it. |
| `FRONTEND_URL` | `https://nexuops.com` | no | Used in email links. `nexuops.com` is the production domain of the Vercel project `nexus-os`. |
| `SENTRY_DSN` | your DSN, or unset | secret-ish | Optional. |

## Security / JWT

| Variable | Production value | Secret | Notes |
|---|---|---|---|
| `SECRET_KEY` | **new** random value, at least 32 chars: `python -c "import secrets; print(secrets.token_urlsafe(48))"` | **secret** | A new key signs everyone out once (access and refresh tokens are JWTs). That's acceptable: production login has returned 500 since the Render database became unreachable. Staging must use a different key. |
| `JWT_ALGORITHM` | *(default `HS256`)* | no | |
| `JWT_ISSUER` | `nexusos` (default) | no | From PR #51, not on main yet. |
| `JWT_AUDIENCE` | `nexusos-api` (prod), `nexusos-api-staging` (staging) | no | From PR #51. Staging tokens are rejected in prod even if a key leaks across environments. |
| `JWT_LEGACY_CLAIMLESS_UNTIL` | **unset** | no | From PR #51. Unset means strict right away. There's nothing to grandfather, because SECRET_KEY changes anyway. |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | *(default 15)* | no | |
| `REFRESH_TOKEN_EXPIRE_DAYS` | *(default 30)* | no | |
| `HSTS_ENABLED` | `true` | no | The Railway edge terminates TLS and only accepts TLS inbound. See SEC-001.md. Staging on `*.up.railway.app`: `true` too. |
| `PROXY_DIAGNOSTICS_ENABLED` | `false` / unset | no | Only on a throwaway staging branch during SEC-001 Phase 2. |
| `PROXY_DIAGNOSTICS_TOKEN` | unset | **secret** | Same. The settings exist on main; the endpoint is in `deploy/railway/sec001/` and is not wired in. |

## Trusted proxy (SEC-001)

| Variable | Value | Notes |
|---|---|---|
| `TRUSTED_PROXY_MODE` | `none` | Railway doesn't document a stable proxy CIDR. Rationale and measurement plan: SEC-001.md. |
| `TRUSTED_PROXY_NETWORKS` | `[]` / unset | JSON list. Never `0.0.0.0/0` or `::/0` (config rejects them). Never a guessed range. |

## CORS

| Variable | Production value | Notes |
|---|---|---|
| `CORS_ORIGINS` | `["https://nexuops.com","https://nexus-os-omega-two.vercel.app"]` | A JSON array with exact origins, no trailing slash. These are the two hosts the Vercel project `nexus-os` serves in production: custom domain `nexuops.com` (`vercel domains inspect nexuops.com` → project `nexus-os`) and the production alias. Do **not** add `www.nexuops.com` (it returns Cloudflare 526 today) or per-branch preview URLs such as `nexus-os-git-*-nexus-labs2.vercel.app`. Preview URLs belong only in **staging** `CORS_ORIGINS`, one exact URL each, because wildcards aren't supported. |

Current Render config, for comparison: a preflight from `https://nexus-os-omega-two.vercel.app` gets **400**, so Render's `CORS_ORIGINS` doesn't include the Vercel origin. The local image test with the value above returned 200 for both origins and 400 for `https://evil.example`.

## Database

| Variable | Railway value | Secret | Notes |
|---|---|---|---|
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | **secret** (reference) | The **private** URL (`postgres.railway.internal`). Never use `DATABASE_PUBLIC_URL`; it only exists if a TCP proxy was added (https://docs.railway.com/guides/postgresql). |
| `DB_POOL_SIZE` | *(default 10)* | no | Per replica. 10+20 overflow is well under Postgres `max_connections` for one replica. |
| `DB_MAX_OVERFLOW` | *(default 20)* | no | |
| `DB_ECHO` | `false` | no | `true` would log SQL with parameters. |

**Driver prefix: no rewrite needed in Railway.** Railway hands out `postgresql://…`. `config.py` already normalises `postgresql://` and `postgres://` to `postgresql+asyncpg://` (`_with_asyncpg_driver`). That's covered by `tests/test_config.py` (`test_bare_postgresql_scheme_gets_asyncpg_driver`, `test_bare_postgres_scheme_gets_asyncpg_driver`, `test_asyncpg_scheme_is_left_unchanged`). It was verified end to end in this branch: the image ran `alembic upgrade head` and served `/api/v1/ready` = 200 with `DATABASE_URL=postgresql://…`. Alembic gets the normalised URL through `migrations/env.py`.

Caveat: don't append libpq-style `?sslmode=…` to `DATABASE_URL`. asyncpg doesn't accept the `sslmode` keyword through SQLAlchemy's URL query. Verified locally: `?sslmode=disable` → `TypeError: connect() got an unexpected keyword argument 'sslmode'`, while `?ssl=disable` works. The Railway private URL has no query string, so leave it as it is. The backup scripts use libpq and handle `sslmode` themselves.

## Redis

| Variable | Railway value | Secret | Notes |
|---|---|---|---|
| `REDIS_URL` | `${{Redis.REDIS_URL}}` | **secret** (reference) | The private URL, including its password. Never `REDIS_PUBLIC_URL`. If Redis is unreachable the limiter **fails open** (no 429s). That's why acceptance checks for a 429 explicitly. |
| `RATE_LIMIT_ENABLED` | `true` | no | `false` only in the test suite. |
| `RATE_LIMIT_PER_MINUTE` | *(default 120)* | no | Auth endpoints have their own fixed limits (login 10/min per resolved IP). |

## AI / email

| Variable | Value | Secret |
|---|---|---|
| `OPENAI_API_KEY` | copy from Render if the assistant is used, otherwise unset (the assistant reports "unavailable") | **secret** |
| `OPENAI_MODEL` | default `gpt-4o-mini` | no |
| `AI_MAX_TOOL_ITERATIONS`, `AI_MAX_HISTORY_MESSAGES`, `AI_REQUEST_TIMEOUT_SECONDS`, `AI_MAX_INPUT_CHARS` | defaults | no |
| `RESEND_API_KEY` | copy from Render if set | **secret** |
| `EMAIL_FROM` | a verified Resend sender on your domain (e.g. `no-reply@nexuops.com` once verified) | no |

## Stripe

Live processing stays off unless the `*_ENABLED` flag is true **and** the keys are present.

| Variable | Value | Secret |
|---|---|---|
| `STRIPE_TENANT_PAYMENTS_ENABLED` | `false`, unless it is `true` on Render today and you intend to keep it | no |
| `STRIPE_BILLING_ENABLED` | `false`, same rule | no |
| `STRIPE_PLATFORM_SECRET_KEY` | from Stripe, only if a flag is true | **secret** |
| `STRIPE_PLATFORM_PUBLISHABLE_KEY` | from Stripe | no (public by design) |
| `STRIPE_PLATFORM_WEBHOOK_SECRET` | **new**: the signing secret of the webhook endpoint you create for the Railway URL | **secret** |
| `STRIPE_CONNECT_WEBHOOK_SECRET` | **new**: same, for the Connect endpoint | **secret** |
| `STRIPE_API_VERSION` | same as Render, or unset | no |
| `STRIPE_HTTP_TIMEOUT_SECONDS` | default 30 | no |
| `STRIPE_PRICE_STARTER` / `_PRO` / `_ENTERPRISE` | Price IDs from the Stripe dashboard | no |
| `PAYMENTS_IDEMPOTENCY_TTL_HOURS` | default 24 | no |

Stripe webhook endpoints point at a URL. If Stripe is in use, add new endpoints for `https://<railway-api>/api/v1/webhooks/stripe/platform` and `https://<railway-api>/api/v1/webhooks/stripe/connect` **before** switching Vercel. Each new endpoint has its own signing secret, so the Render secrets don't carry over. Delete the old endpoints only when Render is decommissioned.

## Variables that must not exist

- Anything pointing at `*.railway.app` from the old `loving-flow` project, or at `*.onrender.com`.
- `DATABASE_PUBLIC_URL` or `REDIS_PUBLIC_URL` referenced from the backend.
- `TRUSTED_PROXY_NETWORKS` containing guessed ranges.

## Frontend (Vercel project `nexus-os`, not Railway)

`VITE_API_BASE_URL=https://<railway-api-domain>/api/v1` is compiled in at build time. Changing it takes effect only after a **redeploy** of the production deployment (RUNBOOK step C6).
