# NexusOS secrets management

How private credentials must be stored for this repository.  
Companion to [SECURITY.md](SECURITY.md) (architecture) and [../SECURITY.md](../SECURITY.md) (vulnerability reporting).

**Never commit real secrets. Never put private keys in `VITE_*` variables.**

---

## 1. What belongs where

| Secret / config | Local development | Production backend (Railway API) | Frontend (Vercel) |
|-----------------|-------------------|----------------------------------|-------------------|
| `SECRET_KEY` (JWT) | Backend `.env` | Railway service env | **Do not store** |
| `DATABASE_URL` / DB passwords | Backend `.env` or Compose | Railway / managed DB | **Do not store** |
| `REDIS_URL` / Redis passwords | Backend `.env` or Compose | Railway | **Do not store** |
| `OPENAI_API_KEY` | Backend `.env` | Railway (optional until AI enabled) | **Do not store** |
| `STRIPE_PLATFORM_SECRET_KEY`, webhook secrets | Backend `.env` | Railway | **Do not store** |
| `STRIPE_PLATFORM_PUBLISHABLE_KEY` | Backend `.env` (server returns it) | Railway | Optional; prefer API-delivered `publishableKey` |
| `RESEND_API_KEY` / SMTP | Backend `.env` | Railway | **Do not store** |
| `VITE_API_BASE_URL` | Frontend `.env` / `.env.local` | n/a | Vercel (public URL to API) |
| `CORS_ORIGINS`, `FRONTEND_URL`, feature flags | Backend `.env` | Railway | Not required on FE |

FastAPI loads settings from the process environment / backend `.env` via `app.core.config.Settings` (`pydantic-settings`). Stripe secret fields use `SecretStr`. OpenAI calls run only in backend services.

---

## 2. Local development

1. Copy `ai-business-os/ai-business-os/.env.example` → `ai-business-os/ai-business-os/backend/.env` (or app-root `.env` used by Compose `env_file`).
2. Fill real values only in ignored files. Templates keep empty placeholders for private keys.
3. Frontend template: `frontend/.env.example` — **only** `VITE_API_BASE_URL`.
4. Restrictive permissions (macOS/Linux):

```bash
chmod 600 ai-business-os/ai-business-os/backend/.env
# if present:
chmod 600 ai-business-os/ai-business-os/backend/.env.backup
chmod 600 .env.local ai-business-os/ai-business-os/frontend/.env.local
```

5. Prefer deleting stale `.env.backup` files after confirming they are not needed (ask before removing shared backups).
6. Docker Compose `abos`/`abos` credentials are **local-dev only** — never reuse in production.

---

## 3. Frontend (`VITE_*`) rules

Vite **embeds** any `VITE_*` value into client JavaScript at build time.

Allowed today:

- `VITE_API_BASE_URL` — public API base path/URL

Forbidden in any `VITE_*` name or frontend source:

- OpenAI keys, Stripe `sk_` / `whsec_` / restricted keys, `SECRET_KEY`, database/Redis URLs with passwords, OIDC/deploy tokens

Stripe Elements uses the **publishable** key returned by the billing API (`publishableKey`), not a secret key in the bundle.

---

## 4. Git

Ignored patterns (root and nested app `.gitignore`):

- `.env`, `.env.*`, `.env.backup`, `.env*.backup`, `*.pem`
- Exception: `!.env.example`
- `.vercel/` (CLI link metadata)

Tracked templates only: `**/.env.example`.

If a real secret ever appears in Git history: **rotate the credential first**, then plan history cleanup separately (requires explicit approval). Deleting the file from `HEAD` does not revoke it.

---

## 5. Production checklist (manual)

### Railway (API / backend service)

Set at least:

- `ENVIRONMENT=production`, `DEBUG` unset/false  
- `SECRET_KEY` (unique, not a known placeholder)  
- `DATABASE_URL`, `REDIS_URL`  
- `CORS_ORIGINS`, `FRONTEND_URL` (HTTPS)  
- Stripe platform + webhook secrets and enable flags as required  
- `OPENAI_API_KEY` only if the assistant should be live  
- `HSTS_ENABLED` / trusted-proxy settings per ops docs  

Do **not** bake these into Docker image `ENV` layers or committed files.

### Vercel (frontend)

Keep:

- `VITE_API_BASE_URL` → production API origin (e.g. `https://api.example.com/api/v1`)

Remove from the frontend project if present (they belong on Railway only):

- `SECRET_KEY`, `DATABASE_*`, `PG*`, `POSTGRES_*`, `REDIS*`, `STRIPE_*SECRET*`, `STRIPE_*WEBHOOK*`, legacy `STRIPE_SECRET_KEY`

Publishable Stripe keys are public by design; still prefer serving them from the API.

### GitHub Actions

CI may use **known test placeholders** (e.g. denylisted `SECRET_KEY` for pytest). Those must never match production.

---

## 6. Verification commands (safe)

```bash
git ls-files | rg '\.env'          # expect only *.env.example
git check-ignore -v path/to/.env   # expect an ignore rule
# After frontend build: scan dist for sk_live_/sk-proj_/whsec_ (should be zero)
```

Do not print `.env` contents in tickets, chat, or CI logs.
