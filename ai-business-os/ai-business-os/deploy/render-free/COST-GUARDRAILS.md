# Cost guardrails: keeping NexusOS at EUR 0 a month

Architecture: Render Free (API), Neon Free (Postgres), Upstash Free (Redis), Vercel (frontends; out of scope here). Facts and quotes: LIMITATIONS.md (Render) and DATA-STORES.md (Neon, Upstash), all checked 2026-12-13.

## What guarantees EUR 0, per provider

| Provider | Guarantee | Remaining way to be charged |
|---|---|---|
| Render | `plan: free` written in `render.yaml` (omitted, Render picks a paid plan). No paid features in the Blueprint (no `disk`, scaling, `preDeployCommand`, Render databases or Key Value, previews). | **A card on the Render workspace.** With a card, outbound bandwidth over 5 GB/month is billed at $0.15/GB, and build minutes over the allowance are billed up to the spend limit. Without a card, Render suspends free services or builds instead. |
| Neon | Free plan is "permanent … no credit card required". Every limit suspends compute or blocks writes; none bills. | Only by adding a card and upgrading. |
| Upstash | Pay-as-you-go starts only "Once you enter your credit card". Without a card, over-quota commands fail ("ERR max requests limit exceeded"). | Only by entering a card. **Adding a card to the Upstash account switches every database on it, including `nexusos-ratelimit`, to pay-as-you-go** (owner-verified; Upstash docs: "Once you enter your credit card, your database will be upgraded to the pay-as-you-go plan"). Never add one. |

**Rule: no payment method on Render, Neon or Upstash.** That makes every overage a suspension or an error, never a bill. If Render already has a card that must stay, set a spend limit, and treat bandwidth as uncapped: Render's docs don't say the spend limit covers bandwidth.

Other guardrails:
- `autoDeployTrigger: "off"`: fewer builds (build minutes) and no surprise deploys.
- Blueprint Auto Sync off: a push to `render.yaml` can't create or change resources by itself.
- One free web service awake: 750 free instance hours per Render workspace; one awake service needs 744 h in a 31-day month. A staging service shares the pool.
- Neon: one project (`nexusos-production`), Frankfurt, no extra branches beyond what you need (10 max).
- Never accept an "Upgrade" prompt anywhere without the owner's decision.

## Monthly check (first of the month and mid-month, about 10 minutes)

Render (dashboard):
1. Billing: upcoming invoice 0.00; payment method none (or a spend limit noted).
2. Usage → Bandwidth below 5 GB. Free instance hours below 750; note the date if over 600. Build minutes within the allowance.
3. Resources: only `nexusos-api` (plan Free). No database or Key Value you didn't create on purpose.
4. Logs: search for `rate_limit.backend_unavailable` (Upstash unreachable or over quota).

Neon (console, project `nexusos-production`):
5. Billing: Free plan, no payment method.
6. Usage: compute (CU-hours) below 100 for the month; storage below 1 GB; egress below 5 GB.

Upstash (console, database `nexusos-ratelimit`):
7. Plan Free, no payment method.
8. Commands this month below 500K; bandwidth below 10 GB.

Email: warnings from any of the three about limits, suspension or upgrades.

## If a limit is hit

| Limit | Effect | Action |
|---|---|---|
| Render instance hours | All free web services suspended until next month | Stop any staging service; don't upgrade without the owner. |
| Render bandwidth, no card | Free services suspended for the rest of the month | Owner decision. |
| Neon CU-hours | Compute suspended; `/ready` 500, logins 500 | Owner decision: wait for the reset, or upgrade (paid). |
| Neon storage 1 GB | Writes fail; data kept | Clean up data or owner decision. |
| Upstash commands | Limiter fails open (logins still authenticate; brute-force throttle off) | Acceptable short-term; owner decision. |

Stop and ask the owner before paying, scaling or upgrading anything.
