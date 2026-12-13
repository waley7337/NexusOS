# Owner instructions: getting what the migration needs from Render

These steps are read-only on Render. Nothing here changes Render, and nothing here goes into chat.

## 1. Is the Render database still alive?

Production symptoms (13 Dec 2026): `/api/v1/ready` = 500 and login = 500 (DB unreachable). The API itself is up. The usual cause on a **free** Render Postgres is expiry:
- "Free Render Postgres databases expire 30 days after creation."
- "An expired Free database is inaccessible unless you upgrade it to a paid compute plan".
- After expiry there is "a grace period of 14 days to upgrade". After that Render deletes it with all data.
- Free databases "don't support any form of backups."

Source: https://render.com/docs/free

In the Render dashboard → **Databases** → the NexusOS database:
- Check the **plan** (Free?) and the **creation date**. Creation date + 30 days = expiry. Expiry + 14 days = deletion.
- Check the database's **status**. Render's docs don't say exactly what an expired database looks like in the dashboard. Look for an expired/suspended banner, and check your email: Render emails before expiry and before the grace period ends.
- If it's expired and still inside the 14-day grace period: **the data can only be saved by upgrading it to a paid plan** (docs: "inaccessible unless you upgrade"). Upgrading costs money and is **your decision**. Then run the backup (step 3) immediately.
- If it's gone (past grace, or deleted): there is nothing to migrate. Railway starts from an empty, migrated database, and users must register again. Tell the engineer. The runbook has a "fresh start" branch.

## 2. Copy the External Database URL, never into chat

Render gives two URLs. The **Internal** URL is "for connections from your other Render services hosted in the same region". The **External** URL is "for connections from everything else". The backup runs from your laptop, so it needs the **External Database URL**. Source: https://render.com/docs/postgresql-creating-connecting

Where: the database's page → **Connect** menu (top right) → **External** tab → copy **External Database URL**. Docs: "Both URLs are available from the Connect menu in the top-right corner of your database's page."

Hand it over safely. In your own terminal, not in chat:

```bash
mkdir -p ~/.nexusos-secrets && chmod 700 ~/.nexusos-secrets
pbpaste > ~/.nexusos-secrets/render-db-url      # right after copying the URL
chmod 600 ~/.nexusos-secrets/render-db-url
pbcopy < /dev/null                              # clear the clipboard
wc -c ~/.nexusos-secrets/render-db-url          # sanity check, prints only a length
```

- Don't paste the URL into chat, a ticket, a commit or a shell command line. Shell history would keep it.
- `pg-backup.sh` refuses the file unless it's yours and mode 600/400, and it never prints the URL.
- Render rejects external connections with `sslmode=disable`. The script sets `sslmode=require` automatically.
- **Access control:** on the database **Info** page → **Networking**, the inbound IP rules apply to the external URL. The default `0.0.0.0/0` allows everyone. If someone narrowed it, add your current IP temporarily for the backup, then remove it again.

## 3. Render environment variables to read (service → Environment)

Open the Render **web service** (`nexusos-1-sngr`) → **Environment**. Write down which of these exist and what kind of value they hold. Don't copy secret values anywhere except into Railway's variables UI later.

| Variable | What to look for |
|---|---|
| `DATABASE_URL` | Does it point at the Render database (`dpg-…`) or at an old **`*.railway.app` / `*.railway.internal` / `*.proxy.rlwy.net`** host from the old Railway project `loving-flow`? A stale external URL would explain "DB unreachable" too. |
| `REDIS_URL` | Is it set at all? If missing or wrong, the limiter fails open, which explains no 429 after 12 bad logins. Does it point at a Railway host? |
| `CORS_ORIGINS` | Does it contain `https://nexus-os-omega-two.vercel.app` and `https://nexuops.com`? Preflight from the Vercel origin is 400 today, so at least the first is missing. |
| `TRUSTED_PROXY_MODE`, `TRUSTED_PROXY_NETWORKS` | Values. If `static`, which CIDRs (and who chose them)? |
| `ENVIRONMENT`, `DEBUG`, `HSTS_ENABLED`, `FRONTEND_URL` | Values. |
| `STRIPE_*_ENABLED` and whether `STRIPE_*` keys are set | Decides whether Stripe webhooks must be re-pointed (ENVIRONMENT.md → Stripe). |
| `OPENAI_API_KEY`, `RESEND_API_KEY`, `EMAIL_FROM`, `SENTRY_DSN` | Set or not. These are copied to Railway later. |
| Anything containing `RAILWAY` or `railway.app` | Leftovers from the old Railway project. List them; don't migrate them. |

Report back **only** the names, whether each is set, and non-secret values (CORS list, modes, flags). Never the URLs or keys.
