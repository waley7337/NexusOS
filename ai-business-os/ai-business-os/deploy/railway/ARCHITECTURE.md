# NexusOS on Railway: target architecture

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| V["Vercel project nexus-os<br/>nexuops.com<br/>nexus-os-omega-two.vercel.app<br/>(static React build)"]
  U -->|"HTTPS API calls<br/>VITE_API_BASE_URL"| E["Railway edge<br/>TLS termination<br/>sets X-Real-IP, X-Forwarded-Proto=https"]
  E -->|"HTTP to $PORT"| B["backend service<br/>FastAPI / uvicorn<br/>non-root, --no-proxy-headers<br/>healthcheck /api/v1/health"]
  subgraph RP["Railway project: private network (*.railway.internal)"]
    B -->|"DATABASE_URL<br/>postgres.railway.internal:5432"| P[("Postgres<br/>+ volume")]
    B -->|"REDIS_URL<br/>redis.railway.internal:6379"| R[("Redis<br/>rate limiter")]
    PD["pre-deploy: bin/predeploy<br/>alembic upgrade head + seed<br/>once per deployment"] -.-> P
  end
  X[Internet] -. "no TCP proxy:<br/>no public route" .-x P
  X -. "no TCP proxy" .-x R
```

## Statements

- **Postgres and Redis have NO public TCP proxy.** Neither database service gets "Public Access" or a TCP proxy. Railway databases are "deployed private by default", and only adding public access "creates a TCP Proxy and populates a `DATABASE_PUBLIC_URL`" (https://docs.railway.com/guides/postgresql; Redis: https://docs.railway.com/guides/redis). The backend uses only the private `DATABASE_URL` / `REDIS_URL`.
  - **One documented exception:** the data copy during cutover or rollback. The laptop running `pg-restore-into.sh` or `pg-backup.sh` has to reach Postgres. A TCP proxy is enabled for that window only, then removed, and removal is verified (RUNBOOK C3/C9, R2). Railway's docs don't describe removing a TCP proxy, so check in the dashboard that `DATABASE_PUBLIC_URL` is gone and the old proxy host:port refuses connections.
- **Only the backend has a public domain.** It's a Railway domain (`*.up.railway.app`), or a custom domain that is **DNS-only** in Cloudflare (SEC-001.md).
- **Client-IP trust** is `TRUSTED_PROXY_MODE=none` (SEC-001.md). uvicorn ignores forwarded headers.
- **Migrations run once per deployment** in the pre-deploy step, in the new image, before it takes traffic. If it fails, the deployment doesn't proceed (https://docs.railway.com/guides/pre-deploy-command). Replicas never migrate at startup.
- **Healthcheck:** `/api/v1/health` (liveness) is checked only at deployment start (https://docs.railway.com/reference/healthchecks). Readiness (`/api/v1/ready`, which checks the DB) is used in smoke tests and external monitoring.
- **Restart policy:** `ON_FAILURE`, up to 5 retries.
- **Backups:** Railway's scheduled volume backups are documented for Pro/Enterprise template databases (https://docs.railway.com/volumes/backups). They aren't documented for Hobby. Until that's resolved, use `deploy/railway/backup/pg-backup.sh` (logical, off-platform). See the RUNBOOK limitations.

## Railway project layout

| Service | Source | Public | Variables |
|---|---|---|---|
| `backend` | GitHub `waley7337/NexusOS`. Root Directory `/ai-business-os/ai-business-os/backend`. Config file `/ai-business-os/ai-business-os/backend/railway.toml` | Railway domain | ENVIRONMENT.md |
| `Postgres` | Railway Postgres template | **no** | template-managed |
| `Redis` | Railway Redis template | **no** | template-managed |

Two environments: `staging` (verify first) and `production`. Environments are isolated from each other (https://docs.railway.com/networking/private-networking/how-it-works).

## Cost estimate (Hobby plan)

Sources (fetched 13 Dec 2026): https://railway.com/pricing and https://docs.railway.com/reference/pricing/plans
- Hobby: "$5 / month", which "includes $5 of resource usage per month".
- vCPU: $20 / vCPU / month.
- Memory: $10 / GB / month.
- Volume: $0.15 / GB / month.
- Egress: $0.05 / GB.
- Hobby limits per service include a 5 GB volume.

Formula: `usage = Σ(avg vCPU × $20 + avg GB RAM × $10) + volume GB × $0.15 + egress GB × $0.05`, and `bill = max($5, usage)`.

| Item | Low | High |
|---|---|---|
| Backend, 0.5 vCPU / 0.5 GB | $10.00 + $5.00 = **$15.00** | **$15.00** |
| Postgres, 0.25 vCPU / 0.25–0.5 GB, volume 1–5 GB | $5.00 + $2.50 + $0.15 = **$7.65** | $5.00 + $5.00 + $0.75 = **$10.75** |
| Redis, 0.05–0.1 vCPU / 64–128 MB | $1.00 + $0.63 = **$1.63** | $2.00 + $1.25 = **$3.25** |
| Egress, 1–5 GB | **$0.05** | **$0.25** |
| **Monthly bill (Hobby)** | **≈ $24** | **≈ $29** |

Of that, about $19–24 is above the included $5.

Uncertainty:
- The inputs are *assumed averages*. Railway bills actual per-minute usage. An idle FastAPI process usually averages well under 0.5 vCPU, so the CPU line is probably pessimistic. Memory is billed on actual use, not limits.
- A staging environment costs extra (roughly the same again, if it runs all month). Delete or scale it down after verification.
- The 5 GB volume case is at the Hobby per-service volume limit.
- Backups (if available) and TCP-proxy traffic during the copy window are billed separately (egress).
- Prices change. Re-check the pricing page before provisioning.
