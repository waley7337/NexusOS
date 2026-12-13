# Runbook: NexusOS backend, Render → Railway

Status: **prepared, not executed.** Every step that creates, changes or costs anything needs the owner's go-ahead at that step.

Companion docs:
- ENVIRONMENT.md: variables
- SEC-001.md: proxy trust
- ARCHITECTURE.md: diagram and cost
- OWNER-RENDER-INSTRUCTIONS.md: Render URL and env inspection

Tools (all in this directory):

| Tool | Purpose |
|---|---|
| `backup/pg-backup.sh` | Logical dump with checksum, row counts and alembic revision. Never prints URLs. |
| `backup/pg-restore-test.sh` | Restores into a throwaway local postgres:16 on an `--internal` Docker network. Runs 15 integrity checks plus a migration rehearsal. |
| `backup/pg-restore-into.sh` | Restores a verified dump into a real target (cutover or rollback). Single transaction. Refuses a non-empty target unless `--replace`, which takes a safety backup first. |
| `acceptance/acceptance.sh` | Black-box smoke, headers, CORS. `--tenants` (staging only) adds tenant isolation. |
| `acceptance/refresh_race_http.py` | SEC-1 refresh race over HTTP. |
| `~/Projects/.nexus-verify-tools/sec001_blackbox.sh` | Rate limiter and XFF spoofing. |
| `sec001/proxy_diagnostics.py` | Temporary edge diagnostic, staging only, if needed. |

Secrets live only in `~/.nexusos-secrets/` (directory 700, files 600). That folder is outside every repo.

## 0. Preconditions

- [ ] PRs #45–#54 are merged to `main`. Railway deploys `main`. Main today does **not** have the SEC-1 refresh fix. Local evidence: `refresh_race_http.py` against main's code gave 7/8 trials where both rotated tokens stayed usable (FAIL); against the release candidate, 0/6 (PASS). Alternative: point the service at a release branch.
- [ ] This branch (`infra/railway`) is merged. It provides `railway.toml`, `bin/predeploy` and the non-root Dockerfile.
- [ ] Owner has run OWNER-RENDER-INSTRUCTIONS.md and knows whether the Render DB is alive, expired-in-grace or gone.
- [ ] Owner has a Railway account on the Hobby plan. Old project `loving-flow`: inspect it and delete it only if it's unused; it's not reused.
- [ ] Docker running locally. `~/.nexusos-backups/` will hold dumps that contain user data (password hashes, emails). Keep it local and encrypted (FileVault). Delete it after the rollback window.

## 1. Staging verification (Railway environment `staging`)

1. Create the project (e.g. `nexusos`) with three services:
   - `backend`: GitHub repo. Root Directory `/ai-business-os/ai-business-os/backend`. Config file path `/ai-business-os/ai-business-os/backend/railway.toml`.
   - `Postgres`: template.
   - `Redis`: template.
   - **Don't add Public Access/TCP proxy to Postgres or Redis.**
2. Set the staging variables per ENVIRONMENT.md: `ENVIRONMENT=staging`, its own `SECRET_KEY`, `JWT_AUDIENCE=nexusos-api-staging`, `CORS_ORIGINS` = the staging frontend origin(s).
3. Deploy, then check the deployment logs:
   - pre-deploy prints `predeploy: alembic current = <head> (head)` and `predeploy: done`;
   - the healthcheck passes;
   - no `Refusing to start with insecure production configuration`.
4. Generate a backend domain (Settings → Networking → Generate Domain). Railway sets the target port from `PORT`.
5. `acceptance/acceptance.sh https://<staging-api> --tenants` → all PASS. Set `ACCEPT_ORIGINS` to the staging origins.
6. `python3 acceptance/refresh_race_http.py https://<staging-api> --register` → PASS.
7. `sec001_blackbox.sh https://<staging-api>` → A and B PASS. Then run part C: `exhaust` from your laptop, then `probe` from a phone hotspot within 60 s. Record whether the bucket is shared. Follow SEC-001.md Phase 2/3 if needed.
8. Rehearse the data path once on staging, with the real Render dump (step C1–C4 below, target label `railway-staging`). This proves Render → Railway works before the real cutover.
9. Suspended accounts: covered by `tests/security/test_refresh_account_status.py` and `test_authorization.py::test_suspended_user_fails_closed` on the release candidate. On staging, optionally check it live:
   1. Log in as a throwaway user and keep its refresh token.
   2. Suspend the user from inside the backend container (`railway ssh` into `backend`, if your CLI has it). This snippet was tested locally:

      ```bash
      SUSPEND_EMAIL=<throwaway email> python -c "
      import asyncio, os
      from sqlalchemy import update
      from app.db.session import AsyncSessionLocal
      from app.models import User
      from app.models.user import UserStatus
      async def m():
          async with AsyncSessionLocal() as s:
              r = await s.execute(update(User).where(User.email == os.environ['SUSPEND_EMAIL']).values(status=UserStatus.SUSPENDED)); await s.commit(); print('suspended rows:', r.rowcount)
      asyncio.run(m())"
      ```

   3. `POST /api/v1/auth/refresh` with the old token must return 401, and login must fail.
10. Browser: build a Vercel **preview** with `VITE_API_BASE_URL=https://<staging-api>/api/v1`. Add that exact preview origin to staging `CORS_ORIGINS`. Register, log in, open dashboard, CRM and invoices. Log out and back in.

Exit criterion: everything in step 1 is green. Then **delete or scale down staging** to stop it costing money.

## 2. Production cutover

The order is fixed: backup Render → restore to Railway → migrate → smoke/acceptance → switch Vercel → monitor.

Expected duration: 60–90 min. The user-visible change happens only at C6.

| # | Step | Command / action | Pass condition |
|---|---|---|---|
| C0 | Freeze writes | Render is already failing on DB (no logins). If the owner revived the DB, **suspend the Render web service** for the window so nothing writes. | `pg-backup.sh` doesn't report "row counts changed" |
| C1 | **Backup Render** | `backup/pg-backup.sh --label render` (reads `~/.nexusos-secrets/render-db-url`) | `backup OK`; `meta.env` shows users/companies counts you recognise |
| C2 | Prove the dump | `BACKEND_IMAGE=<release image> backup/pg-restore-test.sh ~/.nexusos-backups/render-<ts>` | `failed=0`, including the migration rehearsal to the release head and a clean `alembic check` |
| C3 | Open the copy window | Railway → `Postgres` → Settings → Networking → enable TCP proxy. Copy `DATABASE_PUBLIC_URL` into `~/.nexusos-secrets/railway-target-db-url` (chmod 600, same pbpaste method). | file exists, 600 |
| C4 | **Restore to Railway** | `backup/pg-restore-into.sh ~/.nexusos-backups/render-<ts> --target railway --confirm railway` | `row counts match`, alembic revision equals Render's |
| C4b | Rollback-baseline copy | `cp ~/.nexusos-secrets/railway-target-db-url ~/.nexusos-secrets/railway-db-url` (only needed for R2) | - |
| C5 | **Migrate + deploy** | Set the production variables (ENVIRONMENT.md), then deploy `backend`. Pre-deploy runs `alembic upgrade head` and the seed **once**. | log shows `alembic current = <release head> (head)`; healthcheck passes |
| C5b | **Smoke / acceptance** | `acceptance/acceptance.sh https://<prod-api>` (no `--tenants` in prod); `sec001_blackbox.sh https://<prod-api>` (A, B); `refresh_race_http.py` with a dedicated acceptance account (`ACCEPT_*` env, password in a 600 file) | all PASS; 11th bad login → 429 (Redis live) |
| C5c | Data spot check | Log in as a known real user via `curl` (or have that user try) | 200 |
| C6 | **Switch Vercel** | Vercel → `nexus-os` → Settings → Environment Variables → Production `VITE_API_BASE_URL=https://<prod-api>/api/v1` → **Redeploy** production. The value is compiled in, so a redeploy is required. | Bundle on `https://nexuops.com` references the Railway host (`curl -s https://nexuops.com/assets/index-*.js \| grep -o 'https://[^"]*/api/v1'`) |
| C7 | Browser login | `https://nexuops.com` and `https://nexus-os-omega-two.vercel.app`: log in, dashboard, CRM list, logout. DevTools shows no CORS errors. | works on both origins |
| C8 | Stripe (only if enabled) | Add the webhook endpoints for the Railway URL. Put the new signing secrets in Railway variables. Send a test event. | 2xx in the Stripe dashboard |
| C9 | **Close the copy window** | Remove the Postgres TCP proxy. Delete `~/.nexusos-secrets/railway-target-db-url`. | `DATABASE_PUBLIC_URL` gone; `nc -z <old proxy host> <port>` fails |
| C10 | Monitor | First 2 h: Railway metrics and logs (5xx, restarts, memory); `curl /api/v1/ready` every 5 min; re-run `acceptance.sh` at +1 h and +24 h. | no restarts, no 5xx bursts |

### Acceptance checklist (production, C5b–C7)

- [ ] **Auth:** invalid login → 401 (not 500). Known user logs in. `/auth/me` without a token → 401.
- [ ] **Tenant isolation:** `--tenants` passed on staging. The release candidate's tenant-isolation tests are green (729 backend tests). In production, a real user sees only their own company's data.
- [ ] **Refresh race:** `refresh_race_http.py` → PASS (never two usable rotated tokens).
- [ ] **Suspended accounts:** test-suite evidence plus staging check (step 1.9).
- [ ] **Redis 429:** `sec001_blackbox.sh` A → the 11th attempt is 429; B → spoofed XFF doesn't reset it.
- [ ] **Security headers:** HSTS, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`; CORS 200 for both origins, 400 for foreign origins.
- [ ] **DB integrity:** `pg-restore-test.sh` passed on the cutover dump; `pg-restore-into.sh` row counts match; post-migration `alembic current` = release head.
- [ ] **Browser login** on both production origins.

## 3. Rollback

**Window: 72 hours after C6.** After that, Railway is the system of record and rollback means a fresh migration project, not this procedure.

**R1: Fast rollback (no data copy, minutes).** Use it when Railway misbehaves and no important writes have happened yet.
1. Vercel → `nexus-os` → Deployments → promote the previous production deployment (Instant Rollback). Its bundle still has the Render URL baked in. Or set `VITE_API_BASE_URL` back and redeploy.
2. Resume the Render web service if it was suspended in C0.
3. **Limits:** this only helps if Render's database is alive. With today's state (Render DB unreachable), R1 brings back a broken site. Writes made on Railway are invisible to Render until R2.

**R2: Data rollback, Railway → Render.** Use it when Railway has received writes that must survive.
1. Freeze Railway writes: scale `backend` to 0, or remove its domain.
2. Re-open the Postgres TCP proxy (C3) → `~/.nexusos-secrets/railway-db-url`.
3. `backup/pg-backup.sh --label railway`, then `backup/pg-restore-test.sh <dir>` with `UPGRADE_REHEARSAL=0` and `BACKEND_IMAGE` = the image Render runs.
4. Put Render's External URL in `~/.nexusos-secrets/render-target-db-url`, then run `backup/pg-restore-into.sh <dir> --target render --confirm render --replace`. This first saves a safety dump of Render (`render-pre-replace-*`), then drops and recreates `public`, then restores in one transaction.
5. Schema compatibility: the Railway DB is at the release head. Render's code must tolerate that schema. That's true for the current delta, where `d7e8f9a0b1c2` only adds indexes. Check `alembic history` for anything newer before using R2.
6. R1 steps 1–2. Close the TCP proxy (C9).

This path was dry-run end to end locally (see the PR description).

## 4. Render decommission (owner approval required)

Decommission only after **all** of these are true:
- [ ] 7 days on Railway with no rollback, and the 72 h window has passed.
- [ ] Two successful `pg-backup.sh --label railway` dumps. Each passed `pg-restore-test.sh`, and they are stored off the laptop (encrypted).
- [ ] Vercel production and every preview environment use the Railway URL. `grep onrender` over the deployed bundle finds nothing.
- [ ] Stripe webhooks re-pointed and the old endpoints deleted (if Stripe is used).
- [ ] A final Render dump (if its DB is alive) is archived.
- [ ] **Owner's explicit written go-ahead.** Then suspend, and later delete, the Render web service and database. Remove the Render GitHub integration. Remove `*.onrender.com` references from docs and env.

## 5. Fresh-start branch (Render data gone)

If OWNER-RENDER-INSTRUCTIONS step 1 shows the database is deleted: skip C0–C4 and C9. Deploy straight onto the empty Railway Postgres; pre-deploy creates the schema and seeds permissions. Run the acceptance checks. Tell existing users to register again.

## 6. Known limitations / open items

- **Railway-side backups:** volume backups are documented for Pro/Enterprise; Hobby is undocumented. `pg-backup.sh` needs a route to the DB, and the steady state has no TCP proxy. Each manual backup therefore briefly opens a proxy. Better follow-ups: (a) a scheduled backup service inside the Railway project that dumps over the private network to encrypted object storage; or (b) Pro-plan native backups. **Owner decision.**
- **SEC-001:** with mode `none`, public clients may share a rate-limit bucket. See SEC-001.md.
- **`preDeployCommand` per replica:** Railway's docs don't say whether it runs once per deploy or per replica. With a single replica (the default) it runs once. Keep `numReplicas` at 1 until that's confirmed, because two concurrent `alembic upgrade` runs are not coordinated.
- **Postgres major versions:** Railway's template version wasn't checked (no login). The scripts detect server majors and use matching client tools (`pg_restore` ≥ the `pg_dump` that wrote the archive).
