#!/usr/bin/env python3
"""Black-box HTTP acceptance suite for the NexusOS API (FastAPI, /api/v1).

  python full_acceptance.py --api https://host \
      [--origin https://nexuops.com --origin https://nexus-os-omega-two.vercel.app] \
      [--write-tenants] [--rate-limit] [--json out.json]

Without --write-tenants only read-only checks run: health, readiness, security
headers, CORS for every --origin plus a foreign origin, and unauthenticated
access refused on protected routes. (One login attempt for a non-existent
company is made, to prove a bad login is 401 and not 500.)

--write-tenants registers two throwaway companies (names `acc-<timestamp>-a/b`)
and exercises auth, token rotation, every module, tenant isolation and the
finance-aggregate gating. The API has no company-delete endpoint, so the two
tenants stay behind; the records created in tenant A are deleted at the end
(best effort, reported as INFO).

--rate-limit (run last): 11 failed logins in one fresh rate-limit window give
401 x 10 then 429. The limiter keys on the client IP (auth.login, 10 per 60 s
fixed window), so the suite waits for the next window boundary, using the
server's Date header to align.

Output: one line per check, `PASS` / `FAIL` / `NOT TESTABLE` / `N/A`, then a
summary. Exit status 1 on any FAIL. Tokens, passwords and response bodies are
never printed; failure details carry status codes and field names only.

Standard library plus httpx.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import email.utils
import json
import re
import secrets
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

FOREIGN_ORIGIN = "https://evil.example"
OK_DENIED = (403, 404)
RATE_LIMITED_PATHS = {"/auth/login", "/auth/register", "/auth/refresh"}
WINDOW = 60  # app/core/rate_limit.py: fixed 60 s windows


def seconds_to_next_window(api: "Api", r: httpx.Response | None = None) -> float:
    """Seconds until ~1.5 s into the server's next fixed rate-limit window,
    using the server's Date header to cancel clock skew."""
    d = r.headers.get("date") if r is not None else None
    if d is None:
        d = api._send("GET", "/health", None, {}, None).headers.get("date")
    try:
        now = email.utils.parsedate_to_datetime(d).timestamp() + 0.5  # Date has 1 s resolution
    except (TypeError, ValueError):
        now = time.time()
    return WINDOW - (now % WINDOW) + 1.5

# Protected GET routes (path relative to /api/v1) used for the unauthenticated check.
PROTECTED_GETS = [
    "/auth/me",
    "/crm/customers", "/crm/contacts", "/crm/leads", "/crm/deals",
    "/hr/employees", "/hr/attendance", "/hr/leave-requests",
    "/finance/invoices", "/finance/expenses", "/finance/payment-providers/stripe",
    "/inventory/products", "/inventory/warehouses", "/inventory/stock",
    "/projects", "/tasks",
    "/reports/summary", "/dashboard/metrics",
    "/notifications", "/notifications/unread-count",
    "/settings/company", "/assistant/status", "/assistant/conversations",
    "/billing/subscription",
]
PROTECTED_WRITES = [
    ("POST", "/crm/customers", {"companyName": "x"}),
    ("POST", "/finance/invoices", {}),
    ("PATCH", "/settings/company", {"name": "x"}),
    ("POST", "/inventory/stock/adjust", {}),
]


# --------------------------------------------------------------------------- #
# Result bookkeeping
# --------------------------------------------------------------------------- #

class Results:
    def __init__(self) -> None:
        self.items: list[dict] = []
        self._lock = threading.Lock()

    def _add(self, status: str, name: str, detail: str = "") -> bool:
        with self._lock:
            self.items.append({"status": status, "check": name, "detail": detail})
        line = f"{status:<13} {name}"
        if detail:
            line += f"  [{detail}]"
        print(line, flush=True)
        return status == "PASS"

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        return self._add("PASS" if ok else "FAIL", name, detail)

    def not_testable(self, name: str, reason: str) -> None:
        self._add("NOT TESTABLE", name, reason)

    def na(self, name: str, reason: str) -> None:
        self._add("N/A", name, reason)

    def info(self, text: str) -> None:
        print(f"{'INFO':<13} {text}", flush=True)

    def count(self, status: str) -> int:
        return sum(1 for i in self.items if i["status"] == status)


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #

class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.retries = 0
        self.rl_waits = 0
        self.client = httpx.Client(
            base_url=self.base + "/api/v1",
            timeout=httpx.Timeout(45.0),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            headers={"User-Agent": "nexusos-acceptance/1"},
        )

    def req(self, method: str, path: str, *, token: str | None = None, json_body=None,
            headers: dict | None = None, params: dict | None = None,
            rl_retry: bool = True) -> httpx.Response:
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        r = self._send(method, path, json_body, h, params)
        if r.status_code == 429 and rl_retry and path in RATE_LIMITED_PATHS:
            # The per-IP auth limiter (fixed 60 s windows) is shared with any
            # earlier run from this address. A 429 here is not the behaviour
            # under test: wait for the next window and retry once.
            wait = seconds_to_next_window(self, r)
            self.rl_waits += 1
            print(f"{'INFO':<13} {path} rate-limited by an earlier burst; waiting {wait:.0f}s for the next window",
                  flush=True)
            time.sleep(wait)
            r = self._send(method, path, json_body, h, params)
        return r

    def _send(self, method, path, json_body, h, params) -> httpx.Response:
        try:
            return self.client.request(method, path, json=json_body, headers=h, params=params)
        except httpx.RemoteProtocolError:
            # The server closed a kept-alive connection (uvicorn does this after
            # an unhandled 500). The request did not reach the app: retry once.
            self.retries += 1
            return self.client.request(method, path, json=json_body, headers=h, params=params)


def body(r: httpx.Response) -> dict:
    try:
        v = r.json()
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def data(r: httpx.Response):
    return body(r).get("data")


def items_of(r: httpx.Response) -> list:
    d = data(r)
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        return d.get("items") or []
    return []


def ids_of(r: httpx.Response) -> set[str]:
    return {str(i.get("id")) for i in items_of(r) if isinstance(i, dict)}


def err_shape(r: httpx.Response) -> tuple:
    b = body(r)
    errs = b.get("errors") or [{}]
    code = errs[0].get("code") if isinstance(errs, list) and errs and isinstance(errs[0], dict) else None
    return (r.status_code, b.get("message"), code, tuple(sorted(b.keys())))


def jwt_claims(token: str) -> dict:
    """Decode a JWT payload WITHOUT verifying it, only to read claims."""
    try:
        seg = token.split(".")[1]
        seg += "=" * (-len(seg) % 4)
        return json.loads(base64.urlsafe_b64decode(seg))
    except Exception:  # noqa: BLE001
        return {}


def st(r: httpx.Response | None) -> str:
    return "no response" if r is None else str(r.status_code)


# --------------------------------------------------------------------------- #
# Read-only checks
# --------------------------------------------------------------------------- #

def check_security_headers(res: Results, r: httpx.Response, label: str, https: bool) -> None:
    h = {k.lower(): v for k, v in r.headers.items()}
    if https:
        res.check(f"headers[{label}]: Strict-Transport-Security",
                  h.get("strict-transport-security", "").lower().startswith("max-age="),
                  "present" if "strict-transport-security" in h else "missing")
    else:
        res.na(f"headers[{label}]: Strict-Transport-Security", "API scheme is http; HSTS is only required on https")
    res.check(f"headers[{label}]: X-Content-Type-Options nosniff",
              h.get("x-content-type-options", "").lower() == "nosniff", h.get("x-content-type-options", "missing"))
    res.check(f"headers[{label}]: X-Frame-Options DENY",
              h.get("x-frame-options", "").upper() == "DENY", h.get("x-frame-options", "missing"))
    res.check(f"headers[{label}]: X-Request-ID", bool(h.get("x-request-id")),
              "present" if h.get("x-request-id") else "missing")
    server = h.get("server")
    res.check(f"headers[{label}]: no Server version leak",
              server is None or not re.search(r"\d", server),
              f"server={server!r}" if server else "no Server header")


def read_only(res: Results, api: Api, origins: list[str], https: bool) -> None:
    r = api.req("GET", "/health")
    res.check("liveness GET /health is 200", r.status_code == 200, st(r))
    check_security_headers(res, r, "GET /health", https)

    r = api.req("GET", "/ready")
    d = data(r) or {}
    res.check("readiness GET /ready is 200 with database ok",
              r.status_code == 200 and d.get("database") == "ok", st(r))

    # CORS
    for o in origins:
        r = api.req("OPTIONS", "/auth/login", headers={
            "Origin": o, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization,idempotency-key"})
        acao = r.headers.get("access-control-allow-origin")
        res.check(f"CORS preflight allowed for {o}",
                  r.status_code == 200 and acao == o
                  and r.headers.get("access-control-allow-credentials") == "true",
                  f"{st(r)} acao={acao}")
        r = api.req("GET", "/health", headers={"Origin": o})
        res.check(f"CORS simple GET carries ACAO for {o}",
                  r.headers.get("access-control-allow-origin") == o,
                  f"acao={r.headers.get('access-control-allow-origin')}")
    r = api.req("OPTIONS", "/auth/login", headers={
        "Origin": FOREIGN_ORIGIN, "Access-Control-Request-Method": "POST"})
    acao = r.headers.get("access-control-allow-origin")
    res.check(f"CORS preflight refused for foreign origin {FOREIGN_ORIGIN}",
              r.status_code >= 400 and acao is None, f"{st(r)} acao={acao}")
    r = api.req("GET", "/health", headers={"Origin": FOREIGN_ORIGIN})
    acao = r.headers.get("access-control-allow-origin")
    res.check("CORS simple GET from foreign origin has no ACAO", acao is None, f"acao={acao}")

    # Unauthenticated access
    bad = []
    for p in PROTECTED_GETS:
        r = api.req("GET", p)
        if r.status_code != 401:
            bad.append(f"{p}={r.status_code}")
    res.check(f"unauthenticated GET refused (401) on {len(PROTECTED_GETS)} protected routes",
              not bad, ", ".join(bad) or "all 401")
    bad = []
    for m, p, b in PROTECTED_WRITES:
        r = api.req(m, p, json_body=b)
        if r.status_code != 401:
            bad.append(f"{m} {p}={r.status_code}")
    res.check("unauthenticated writes refused (401)", not bad, ", ".join(bad) or "all 401")
    r = api.req("GET", "/crm/customers", token="not.a.jwt")
    res.check("garbage bearer token refused (401)", r.status_code == 401, st(r))
    check_security_headers(res, r, "401 response", https)

    r = api.req("POST", "/auth/login", json_body={
        "companySlug": f"acc-none-{secrets.token_hex(4)}", "email": "nobody@example.com",
        "password": "not-a-real-password-1"})
    res.check("invalid login is 401 (not 500: database reachable)", r.status_code == 401, st(r))


# --------------------------------------------------------------------------- #
# Write checks
# --------------------------------------------------------------------------- #

class Tenant:
    def __init__(self, label: str, prefix: str) -> None:
        self.label = label
        self.company_name = f"{prefix}{label}"
        self.email = f"{prefix}{label}-owner@example.com"
        self.password = "Acc-" + secrets.token_urlsafe(18) + "9a"
        self.slug: str | None = None
        self.user_id: str | None = None
        self.access: str | None = None
        self.refresh: str | None = None


def register(res: Results, api: Api, t: Tenant) -> bool:
    r = api.req("POST", "/auth/register", json_body={
        "companyName": t.company_name, "firstName": "Acc", "lastName": t.label.upper(),
        "email": t.email, "password": t.password})
    d = data(r) or {}
    ok = r.status_code == 201 and bool(d.get("accessToken")) and bool(d.get("refreshToken"))
    if ok:
        t.access, t.refresh = d["accessToken"], d["refreshToken"]
        t.slug = (d.get("user") or {}).get("companySlug")
        t.user_id = (d.get("user") or {}).get("id")
    res.check(f"register tenant {t.label.upper()} (201, tokens, slug)", ok and bool(t.slug), st(r))
    return ok and bool(t.slug)


def login(api: Api, t: Tenant, password: str | None = None, slug: str | None = None,
          email: str | None = None) -> httpx.Response:
    return api.req("POST", "/auth/login", json_body={
        "companySlug": slug or t.slug, "email": email or t.email,
        "password": password if password is not None else t.password})


def auth_checks(res: Results, api: Api, a: Tenant, b: Tenant) -> None:
    r = login(api, a)
    d = data(r) or {}
    ok = r.status_code == 200 and d.get("accessToken") and d.get("refreshToken")
    res.check("login tenant A owner (200, token pair)", bool(ok), st(r))
    if ok:
        a.access, a.refresh = d["accessToken"], d["refreshToken"]

    r = api.req("GET", "/auth/me", token=a.access)
    d = data(r) or {}
    user = d.get("user") or {}
    perms = d.get("permissions") or []
    res.check("GET /auth/me returns the owner of tenant A",
              r.status_code == 200 and user.get("companySlug") == a.slug and user.get("role") == "owner"
              and user.get("email") == a.email and "customers.read" in perms,
              f"{st(r)} role={user.get('role')} perms={len(perms)}")
    res.check("GET /auth/me exposes no password/hash fields",
              not re.search(r"password|hash", json.dumps(d), re.I), "field scan")

    wrong = login(api, a, password=a.password + "x")
    res.check("wrong password is 401", wrong.status_code == 401, st(wrong))
    unknown_co = login(api, a, slug=f"acc-nonexistent-{secrets.token_hex(5)}")
    res.check("unknown company is 401", unknown_co.status_code == 401, st(unknown_co))
    res.check("unknown company and wrong password give the same error shape (no enumeration)",
              err_shape(wrong) == err_shape(unknown_co),
              "same" if err_shape(wrong) == err_shape(unknown_co) else
              f"{err_shape(wrong)[0]}/{err_shape(wrong)[2]} vs {err_shape(unknown_co)[0]}/{err_shape(unknown_co)[2]}")
    unknown_em = login(api, a, email=f"nobody-{secrets.token_hex(4)}@example.com")
    res.check("unknown email in a real company gives the same error shape",
              err_shape(wrong) == err_shape(unknown_em), f"{st(unknown_em)}")

    # Logout: uses tenant B's registration session.
    r = api.req("POST", "/auth/logout", json_body={"refreshToken": b.refresh})
    res.check("POST /auth/logout is 200", r.status_code == 200, st(r))
    r = api.req("POST", "/auth/refresh", json_body={"refreshToken": b.refresh})
    res.check("refresh token is rejected after logout (401)", r.status_code == 401, st(r))
    r = api.req("GET", "/auth/me", token=b.access)
    res.check("tenant B access token still valid after logout (stateless JWT, expected)",
              r.status_code == 200, st(r))


def token_checks(res: Results, api: Api, a: Tenant) -> None:
    claims = jwt_claims(a.access or "")
    res.check("access token carries iss and aud claims",
              bool(claims.get("iss")) and bool(claims.get("aud")),
              f"iss={claims.get('iss')!r} aud={claims.get('aud')!r}")
    res.check("access token carries type=access, exp and company_id",
              claims.get("type") == "access" and "exp" in claims and "company_id" in claims,
              f"type={claims.get('type')!r}")
    rc = jwt_claims(a.refresh or "")
    res.check("refresh token carries iss, aud and type=refresh",
              bool(rc.get("iss")) and bool(rc.get("aud")) and rc.get("type") == "refresh",
              f"type={rc.get('type')!r}")

    r1 = a.refresh
    r = api.req("POST", "/auth/refresh", json_body={"refreshToken": r1})
    d = data(r) or {}
    r2 = d.get("refreshToken")
    res.check("refresh works (200) and rotates the refresh token",
              r.status_code == 200 and bool(r2) and r2 != r1 and bool(d.get("accessToken")), st(r))
    if not r2:
        res.check("refresh rotation prerequisites", False, "no rotated token; skipping reuse checks")
        return
    new_access = d.get("accessToken")
    rr = api.req("GET", "/auth/me", token=new_access)
    res.check("access token from refresh works on /auth/me", rr.status_code == 200, st(rr))

    r = api.req("POST", "/auth/refresh", json_body={"refreshToken": r2})
    r3 = (data(r) or {}).get("refreshToken")
    res.check("rotated refresh token works once (200)", r.status_code == 200 and bool(r3), st(r))

    r = api.req("POST", "/auth/refresh", json_body={"refreshToken": r1})
    res.check("reusing an old (rotated) refresh token is rejected (401)", r.status_code == 401, st(r))
    if r3:
        r = api.req("POST", "/auth/refresh", json_body={"refreshToken": r3})
        res.check("reuse revokes the family: latest refresh token now rejected (401)",
                  r.status_code == 401, st(r))

    # Concurrent refresh. Rule (auth_service.refresh): the rotation is an atomic
    # UPDATE ... WHERE revoked_at IS NULL, so exactly one request wins; every
    # other one gets 401 (losers that arrive after the commit take the reuse
    # path, which also revokes the winner's new session).
    lr = login(api, a)
    tok = (data(lr) or {}).get("refreshToken")
    if lr.status_code != 200 or not tok:
        res.check("concurrent refresh: fresh login", False, st(lr))
        return
    n = 10
    barrier = threading.Barrier(n)

    def one(_):
        barrier.wait(timeout=30)
        try:
            return api.req("POST", "/auth/refresh", json_body={"refreshToken": tok}, rl_retry=False).status_code
        except httpx.HTTPError as exc:
            return f"err:{type(exc).__name__}"

    with cf.ThreadPoolExecutor(n) as ex:
        statuses = list(ex.map(one, range(n)))
    wins = statuses.count(200)
    tally = {str(s): statuses.count(s) for s in set(statuses)}
    res.check("concurrent refresh x10 with one token: never more than one success",
              wins <= 1, f"statuses={tally}")
    res.check("concurrent refresh x10: exactly one winner, all others 401 (code's rule)",
              wins == 1 and statuses.count(401) == n - 1, f"statuses={tally}")


def mk(res: Results, api: Api, tok: str, name: str, path: str, payload: dict,
       expect=(201,)) -> dict | None:
    r = api.req("POST", path, token=tok, json_body=payload)
    d = data(r)
    ok = r.status_code in expect and isinstance(d, dict) and d.get("id")
    detail = st(r)
    if not ok and r.status_code == 422:
        detail += " fields=" + ",".join(str(e.get("field")) for e in (body(r).get("errors") or [])[:5])
    elif not ok:
        detail += f" code={err_shape(r)[2]}"
    res.check(f"A create {name}", bool(ok), detail)
    return d if ok else None


class Rec:
    """A record created in tenant A, plus how tenant B must fail to touch it."""

    def __init__(self, name: str, rid: str, item_path: str, list_path: str | None,
                 patch: tuple[str, str, dict] | None, delete_path: str | None,
                 verify: tuple[str, object] | None = None) -> None:
        self.name, self.id, self.item_path, self.list_path = name, rid, item_path, list_path
        self.patch, self.delete_path, self.verify = patch, delete_path, verify


def crud(res: Results, api: Api, tok: str, name: str, base: str, payload: dict,
         update: dict, verify_field: str, verify_value, b_update: dict | None = None,
         list_params: dict | None = None, has_delete: bool = True) -> Rec | None:
    created = mk(res, api, tok, name, base, payload)
    if not created:
        return None
    rid = str(created["id"])
    item = f"{base}/{rid}"
    r = api.req("GET", base, token=tok, params={"pageSize": 100, **(list_params or {})})
    res.check(f"A list {name} contains the new id", r.status_code == 200 and rid in ids_of(r), st(r))
    r = api.req("GET", item, token=tok)
    res.check(f"A get {name} by id", r.status_code == 200 and str((data(r) or {}).get("id")) == rid, st(r))
    r = api.req("PATCH", item, token=tok, json_body=update)
    got = (data(r) or {}).get(verify_field)
    res.check(f"A update {name} (PATCH)", r.status_code == 200 and _eq(got, verify_value),
              f"{st(r)} {verify_field} updated={_eq(got, verify_value)}")
    return Rec(name, rid, item, base, ("PATCH", item, b_update or update_for_b(update)),
               item if has_delete else None, (verify_field, verify_value))


def _eq(a, b) -> bool:
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return str(a) == str(b)


def update_for_b(update: dict) -> dict:
    """Same keys as A's update, free-text values replaced with B's tamper value."""
    return {k: ("pwned-by-b" if isinstance(v, str) and v.startswith("acc-") else v)
            for k, v in update.items()}


def module_checks(res: Results, api: Api, a: Tenant, prefix: str) -> tuple[list[Rec], dict]:
    tok = a.access
    recs: list[Rec] = []
    ctx: dict = {}
    today = date.today()
    u = secrets.token_hex(3)

    cust = crud(res, api, tok, "customer", "/crm/customers",
                {"companyName": f"{prefix}customer", "email": f"cust-{u}@example.com", "status": "active"},
                {"industry": "acc-industry-updated"}, "industry", "acc-industry-updated")
    if cust:
        recs.append(cust)
        ctx["customer"] = cust.id
        contact = crud(res, api, tok, "contact", "/crm/contacts",
                       {"customerId": cust.id, "firstName": "Acc", "lastName": "Contact"},
                       {"position": "acc-position-updated"}, "position", "acc-position-updated")
        if contact:
            recs.append(contact)
        lead = crud(res, api, tok, "lead", "/crm/leads",
                    {"customerId": cust.id, "estimatedValue": "5000", "probability": 40},
                    {"probability": 60}, "probability", 60, b_update={"probability": 1})
        if lead:
            recs.append(lead)
            ctx["lead"] = lead.id
            deal = crud(res, api, tok, "deal", "/crm/deals",
                        {"leadId": lead.id, "value": "4321.00", "currency": "USD"},
                        {"value": "4999.00"}, "value", "4999.00", b_update={"value": "1.00"})
            if deal:
                recs.append(deal)

    emp = crud(res, api, tok, "employee", "/hr/employees",
               {"employeeNumber": f"ACC-{u}", "firstName": "Acc", "lastName": "Employee",
                "workEmail": f"emp-{u}@example.com", "department": "QA"},
               {"department": "acc-dept-updated"}, "department", "acc-dept-updated")
    # hireDate is a valid, optional EmployeeCreate/EmployeeUpdate field; checked
    # separately so a failure here does not hide the rest of the HR coverage.
    r = api.req("POST", "/hr/employees", token=tok, json_body={
        "employeeNumber": f"ACC-{u}-H", "firstName": "Acc", "lastName": "Hired",
        "hireDate": today.isoformat()})
    res.check("A create employee with hireDate (201)", r.status_code == 201,
              f"{st(r)} code={err_shape(r)[2] if r.status_code >= 400 else '-'}")
    if r.status_code == 201:
        recs.append(Rec("employee (hireDate)", str(data(r)["id"]), f"/hr/employees/{data(r)['id']}",
                        "/hr/employees", ("PATCH", f"/hr/employees/{data(r)['id']}", {"department": "x"}),
                        f"/hr/employees/{data(r)['id']}"))
    if emp:
        r = api.req("PATCH", emp.item_path, token=tok, json_body={"hireDate": today.isoformat()})
        res.check("A update employee hireDate (PATCH 200)", r.status_code == 200,
                  f"{st(r)} code={err_shape(r)[2] if r.status_code >= 400 else '-'}")
        recs.append(emp)
        ctx["employee"] = emp.id
        cin = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=8)
        att = crud(res, api, tok, "attendance", "/hr/attendance",
                   {"employeeId": emp.id, "date": today.isoformat(),
                    "clockIn": cin.isoformat(), "clockOut": (cin + timedelta(hours=8)).isoformat()},
                   {"hoursWorked": "7.50"}, "hoursWorked", "7.50", b_update={"hoursWorked": "1.00"})
        if att:
            recs.append(att)
        leave = mk(res, api, tok, "leave request", "/hr/leave-requests",
                   {"employeeId": emp.id, "leaveType": "vacation",
                    "startDate": (today + timedelta(days=30)).isoformat(),
                    "endDate": (today + timedelta(days=32)).isoformat(), "reason": "acceptance"})
        if leave:
            lid = str(leave["id"])
            r = api.req("GET", "/hr/leave-requests", token=tok, params={"pageSize": 100})
            res.check("A list leave request contains the new id", r.status_code == 200 and lid in ids_of(r), st(r))
            r = api.req("GET", f"/hr/leave-requests/{lid}", token=tok)
            res.check("A get leave request by id", r.status_code == 200, st(r))
            # No PATCH/DELETE route exists for leave requests; the update is approve.
            rec = Rec("leave request", lid, f"/hr/leave-requests/{lid}", "/hr/leave-requests",
                      ("POST", f"/hr/leave-requests/{lid}/reject", None), None,
                      ("approvalStatus", "approved"))
            r = api.req("POST", f"/hr/leave-requests/{lid}/approve", token=tok)
            res.check("A update leave request (approve)",
                      r.status_code == 200 and (data(r) or {}).get("approvalStatus") == "approved", st(r))
            recs.append(rec)

    if cust:
        inv_payload = {
            "invoiceNumber": f"ACC-{u}", "customerId": cust.id, "issueDate": today.isoformat(),
            "dueDate": (today + timedelta(days=30)).isoformat(), "currency": "USD",
            "items": [{"description": "Acceptance work", "quantity": "2", "unitPrice": "500.00"}]}
        due2 = (today + timedelta(days=45)).isoformat()
        inv = crud(res, api, tok, "invoice", "/finance/invoices", inv_payload,
                   {"dueDate": due2}, "dueDate", due2,
                   b_update={"dueDate": (today + timedelta(days=90)).isoformat()})
        if inv:
            recs.append(inv)
            ctx["invoice"] = inv.id
            r = api.req("POST", f"/finance/invoices/{inv.id}/send", token=tok)
            res.check("A send invoice (draft -> sent)",
                      r.status_code == 200 and (data(r) or {}).get("status") == "sent",
                      f"{st(r)} status={(data(r) or {}).get('status')}")
            key = f"acc-{uuid.uuid4()}"
            pay = {"amount": "100.00", "currency": "USD", "paymentDate": today.isoformat(),
                   "paymentMethod": "bank_transfer", "notes": "acceptance"}
            r = api.req("POST", f"/finance/invoices/{inv.id}/payments", token=tok, json_body=pay,
                        headers={"Idempotency-Key": key})
            pid = str((data(r) or {}).get("id") or "")
            res.check("A record manual payment with Idempotency-Key (201)", r.status_code == 201 and bool(pid),
                      f"{st(r)} code={err_shape(r)[2] if r.status_code >= 400 else '-'}")
            r2 = api.req("POST", f"/finance/invoices/{inv.id}/payments", token=tok, json_body=pay,
                         headers={"Idempotency-Key": key})
            res.check("payment replay with the same Idempotency-Key returns the same payment",
                      r2.status_code in (200, 201) and str((data(r2) or {}).get("id")) == pid, st(r2))
            r3 = api.req("POST", f"/finance/invoices/{inv.id}/payments", token=tok,
                         json_body={**pay, "amount": "101.00"}, headers={"Idempotency-Key": key})
            res.check("same Idempotency-Key with a different body is refused (4xx)",
                      400 <= r3.status_code < 500, st(r3))
            r4 = api.req("POST", f"/finance/invoices/{inv.id}/payments", token=tok, json_body=pay)
            res.check("manual payment without Idempotency-Key is refused (4xx)",
                      400 <= r4.status_code < 500, st(r4))
            if pid:
                ctx["payment"] = pid
                r = api.req("GET", f"/finance/payments/{pid}", token=tok)
                res.check("A get payment by id", r.status_code == 200, st(r))
                r = api.req("GET", f"/finance/invoices/{inv.id}/payments", token=tok)
                res.check("A list invoice payments contains the payment", r.status_code == 200 and pid in ids_of(r), st(r))
                r = api.req("GET", f"/finance/invoices/{inv.id}", token=tok)
                res.check("A invoice status is partially_paid after the payment",
                          (data(r) or {}).get("status") == "partially_paid",
                          f"status={(data(r) or {}).get('status')}")

    exp = crud(res, api, tok, "expense", "/finance/expenses",
               {"category": "Travel", "amount": "42.50", "currency": "USD", "date": today.isoformat(),
                "description": "acceptance"},
               {"description": "acc-expense-updated"}, "description", "acc-expense-updated")
    if exp:
        recs.append(exp)

    prod = crud(res, api, tok, "product", "/inventory/products",
                {"sku": f"ACC-{u}", "name": f"{prefix}product", "price": "10.00", "cost": "4.00"},
                {"name": "acc-product-updated"}, "name", "acc-product-updated")
    wh = crud(res, api, tok, "warehouse", "/inventory/warehouses",
              {"name": f"{prefix}warehouse", "address": "1 Test Road"},
              {"address": "acc-address-updated"}, "address", "acc-address-updated")
    for x in (prod, wh):
        if x:
            recs.append(x)
    if prod and wh:
        ctx["product"], ctx["warehouse"] = prod.id, wh.id
        r = api.req("POST", "/inventory/stock/adjust", token=tok,
                    json_body={"productId": prod.id, "warehouseId": wh.id, "delta": "5", "reason": "acceptance"})
        sid = str((data(r) or {}).get("id") or "")
        res.check("A stock adjust (+5)", r.status_code == 200 and _eq((data(r) or {}).get("quantity"), 5),
                  f"{st(r)} qty={(data(r) or {}).get('quantity')}")
        r = api.req("GET", "/inventory/stock", token=tok, params={"productId": prod.id})
        res.check("A list stock shows the adjusted level", r.status_code == 200 and sid in ids_of(r), st(r))
        ctx["stock"] = sid

    proj = crud(res, api, tok, "project", "/projects", {"name": f"{prefix}project", "priority": "high"},
                {"progress": 25}, "progress", 25, b_update={"progress": 99})
    if proj:
        recs.append(proj)
        ctx["project"] = proj.id
        task = crud(res, api, tok, "task", "/tasks", {"projectId": proj.id, "title": "Acceptance task"},
                    {"status": "in_progress"}, "status", "in_progress",
                    b_update={"status": "canceled", "title": "pwned-by-b"})
        if task:
            recs.append(task)

    # Read-only module endpoints
    r = api.req("GET", "/reports/summary", token=tok)
    d = data(r) or {}
    fin = d.get("finance") or {}
    res.check("A GET /reports/summary (owner sees finance section and own counts)",
              r.status_code == 200 and "finance" in d and (d.get("crm") or {}).get("customerCount", 0) >= 1
              and (fin.get("paymentsCollected") or {}).get("count", 0) >= 1,
              f"{st(r)} sections={sorted(d)}")
    r = api.req("GET", "/dashboard/metrics", token=tok)
    d = data(r) or {}
    res.check("A GET /dashboard/metrics (owner sees finance, crm, hr, inventory, projects)",
              r.status_code == 200 and {"finance", "crm", "hr", "inventory", "projects"} <= set(d)
              and (d.get("finance") or {}).get("openInvoiceCount", 0) >= 1,
              f"{st(r)} sections={sorted(d)}")
    for p in ("/notifications", "/notifications/unread-count", "/settings/company",
              "/finance/payment-providers/stripe", "/billing/subscription", "/assistant/conversations"):
        r = api.req("GET", p, token=tok)
        extra = ""
        ok = r.status_code == 200
        if p == "/settings/company":
            ok = ok and (data(r) or {}).get("slug") == a.slug
            extra = " slug matches" if ok else ""
        res.check(f"A GET {p}", ok, st(r) + extra)
    r = api.req("PATCH", "/settings/company", token=tok, json_body={"industry": "acc-settings-industry"})
    res.check("A PATCH /settings/company", r.status_code == 200
              and (data(r) or {}).get("industry") == "acc-settings-industry", st(r))
    ctx["settings_industry"] = "acc-settings-industry"

    r = api.req("GET", "/assistant/status", token=tok)
    d = data(r) or {}
    raw = r.text
    leak = re.search(r"sk-[A-Za-z0-9_\-]{8,}|api[_-]?key|secret|bearer", raw, re.I)
    res.check("A GET /assistant/status returns without leaking keys",
              r.status_code == 200 and set(d) <= {"available", "modelName", "maxToolIterations"} and not leak,
              f"{st(r)} fields={sorted(d)} available={d.get('available')}")
    return recs, ctx


def isolation_checks(res: Results, api: Api, a: Tenant, b: Tenant, recs: list[Rec], ctx: dict) -> None:
    btok = b.access
    for rec in recs:
        r = api.req("GET", rec.item_path, token=btok)
        res.check(f"isolation: B GET A's {rec.name} refused", r.status_code in OK_DENIED, st(r))
        if rec.patch:
            m, p, payload = rec.patch
            r = api.req(m, p, token=btok, json_body=payload)
            res.check(f"isolation: B {m} A's {rec.name} refused", r.status_code in OK_DENIED, st(r))
        if rec.list_path:
            r = api.req("GET", rec.list_path, token=btok, params={"pageSize": 100})
            res.check(f"isolation: B list {rec.list_path} excludes A's {rec.name}",
                      r.status_code == 200 and rec.id not in ids_of(r), f"{st(r)} items={len(items_of(r))}")

    # Cross-tenant references and nested resources.
    cross = []
    if ctx.get("customer"):
        cross += [("POST", "/crm/contacts", {"customerId": ctx["customer"], "firstName": "B", "lastName": "X"}),
                  ("POST", "/crm/leads", {"customerId": ctx["customer"]}),
                  ("POST", "/finance/invoices", {
                      "invoiceNumber": "B-1", "customerId": ctx["customer"], "issueDate": date.today().isoformat(),
                      "dueDate": date.today().isoformat(), "items": [{"description": "x", "unitPrice": "1.00"}]}),
                  ("GET", f"/crm/customers/{ctx['customer']}/notes", None)]
    if ctx.get("lead"):
        cross.append(("POST", "/crm/deals", {"leadId": ctx["lead"], "value": "1.00"}))
    if ctx.get("employee"):
        cross += [("POST", "/hr/attendance", {"employeeId": ctx["employee"], "date": "2020-01-01"}),
                  ("POST", "/hr/leave-requests", {"employeeId": ctx["employee"], "leaveType": "sick",
                                                  "startDate": "2030-01-01", "endDate": "2030-01-02"})]
    if ctx.get("project"):
        cross.append(("POST", "/tasks", {"projectId": ctx["project"], "title": "B task"}))
    if ctx.get("invoice"):
        cross += [("POST", f"/finance/invoices/{ctx['invoice']}/send", None),
                  ("POST", f"/finance/invoices/{ctx['invoice']}/void", None),
                  ("GET", f"/finance/invoices/{ctx['invoice']}/payments", None),
                  ("POST", f"/finance/invoices/{ctx['invoice']}/payments",
                   {"amount": "1.00", "currency": "USD", "paymentDate": date.today().isoformat(),
                    "paymentMethod": "cash"})]
    if ctx.get("payment"):
        cross += [("GET", f"/finance/payments/{ctx['payment']}", None),
                  ("POST", f"/finance/payments/{ctx['payment']}/refund", {"amount": "1.00", "reason": "b"})]
    if ctx.get("product") and ctx.get("warehouse"):
        cross.append(("POST", "/inventory/stock/adjust",
                      {"productId": ctx["product"], "warehouseId": ctx["warehouse"], "delta": "100", "reason": "b"}))
    # A reference to another tenant's record must be refused exactly as a
    # reference to a record that does not exist (same status and error code),
    # so B can neither act on A's data nor learn that the id exists. Some
    # routes answer 422 ("must belong to the current company") by design.
    a_ids = {v for k, v in ctx.items() if isinstance(v, str) and re.fullmatch(UUID_RE, v)}
    for m, p, payload in cross:
        def send(path, pl):
            hdr = ({"Idempotency-Key": f"acc-b-{uuid.uuid4()}"}
                   if m == "POST" and path.endswith(("/payments", "/refund")) else None)
            return api.req(m, path, token=btok, json_body=pl, headers=hdr)
        r = send(p, payload)
        fake = {i: str(uuid.uuid4()) for i in a_ids}
        p2, pl2 = p, json.dumps(payload) if payload is not None else None
        for i, f in fake.items():
            p2 = p2.replace(i, f)
            pl2 = pl2.replace(i, f) if pl2 else pl2
        r2 = send(p2, json.loads(pl2) if pl2 else None)
        same = (r.status_code, err_shape(r)[2]) == (r2.status_code, err_shape(r2)[2])
        res.check(f"isolation: B {m} {redact_ids(p)} with A's ids refused like a nonexistent id",
                  r.status_code in (400, 403, 404, 422) and same,
                  f"A-id={st(r)}/{err_shape(r)[2]} random-id={st(r2)}/{err_shape(r2)[2]}")

    if ctx.get("stock"):
        r = api.req("GET", "/inventory/stock", token=btok, params={"pageSize": 100})
        res.check("isolation: B list stock excludes A's stock level",
                  r.status_code == 200 and ctx["stock"] not in ids_of(r), st(r))
        r = api.req("GET", "/inventory/stock", token=btok, params={"productId": ctx["product"]})
        res.check("isolation: B stock filtered by A's productId is empty or refused",
                  (r.status_code == 200 and not items_of(r)) or r.status_code in OK_DENIED + (422,),
                  f"{st(r)} items={len(items_of(r))}")

    # Aggregates: B is a fresh tenant, so every figure must be zero/empty.
    r = api.req("GET", "/reports/summary", token=btok)
    d = data(r) or {}
    fin = d.get("finance") or {}
    crm = d.get("crm") or {}
    res.check("isolation: B reports summary shows none of A's figures",
              r.status_code == 200 and not fin.get("invoicesByStatus")
              and (fin.get("paymentsCollected") or {}).get("count", 0) == 0
              and all(v == 0 for v in crm.values()) and (d.get("inventory") or {}).get("lowStockCount", 0) == 0,
              f"{st(r)} crm={crm} invoiceStatuses={len(fin.get('invoicesByStatus') or {})}")
    r = api.req("GET", "/dashboard/metrics", token=btok)
    d = data(r) or {}
    nums = _numbers(d, skip={"asOf", "monthStart"})
    res.check("isolation: B dashboard metrics are all zero (none of A's figures)",
              r.status_code == 200 and nums and all(v == 0 for v in nums.values()),
              f"{st(r)} nonzero={[k for k, v in nums.items() if v != 0]}")
    r = api.req("GET", "/settings/company", token=btok)
    res.check("isolation: B settings show B's own company",
              r.status_code == 200 and (data(r) or {}).get("slug") == b.slug
              and (data(r) or {}).get("industry") != ctx.get("settings_industry"), st(r))
    r = api.req("GET", "/notifications", token=btok)
    res.check("isolation: B notifications list is empty", r.status_code == 200 and not items_of(r),
              f"{st(r)} items={len(items_of(r))}")

    # DELETE attempts last, then prove A's records are intact and unmodified.
    for rec in recs:
        if rec.delete_path:
            r = api.req("DELETE", rec.delete_path, token=btok)
            res.check(f"isolation: B DELETE A's {rec.name} refused", r.status_code in OK_DENIED, st(r))
    for rec in recs:
        r = api.req("GET", rec.item_path, token=a.access)
        d = data(r) or {}
        f, v = rec.verify or (None, None)
        res.check(f"isolation: A's {rec.name} still exists and unmodified after B's attempts",
                  r.status_code == 200 and (f is None or _eq(d.get(f), v)),
                  f"{st(r)} {f}={'unchanged' if f and _eq(d.get(f), v) else 'CHANGED'}")


UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def redact_ids(p: str) -> str:
    return re.sub(UUID_RE, "{id}", p)


def _numbers(d, prefix="", skip=frozenset()) -> dict:
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            if k in skip:
                continue
            out.update(_numbers(v, f"{prefix}{k}.", skip))
    elif isinstance(d, (int, float)) and not isinstance(d, bool):
        out[prefix.rstrip(".")] = float(d)
    elif isinstance(d, str) and re.fullmatch(r"-?\d+(\.\d+)?", d):
        out[prefix.rstrip(".")] = float(d)
    return out


def rbac_and_suspension(res: Results) -> None:
    reason = ("the API has no endpoint that creates users, invites users, assigns roles or changes "
              "a user's status: the only user creation is POST /auth/register, which makes the Owner "
              "of a NEW company; /settings exposes only the company profile; the users.invite, "
              "users.manage and roles.manage permissions exist in the seed catalog but no route uses them")
    res.not_testable("RBAC: Viewer refused on write endpoints (403)", reason)
    res.not_testable("RBAC: Viewer gets no finance section in /reports/summary and no finance in /dashboard/metrics",
                     reason + " (code path: app/core/permissions.py FINANCE_AGGREGATE_PERMISSIONS; covered "
                     "in-process by tests/test_reports_permissions.py and tests/test_dashboard_permissions.py)")
    res.not_testable("RBAC: mid role (Manager/Employee) allowed and refused routes", reason)
    res.not_testable("suspended user: login and existing access token refused",
                     "no API can suspend or deactivate a user (UserStatus.SUSPENDED / is_active are only "
                     "read, in auth_service.login/refresh and dependencies/auth.py; nothing writes them); "
                     "covered in-process by tests/security/test_refresh_account_status.py")


def cleanup(res: Results, api: Api, a: Tenant, recs: list[Rec]) -> None:
    order = ["task", "project", "attendance", "deal", "lead", "contact", "expense",
             "product", "warehouse", "employee", "employee (hireDate)", "invoice", "customer"]
    by = {r.name: r for r in recs}
    out = []
    for n in order:
        rec = by.get(n)
        if rec and rec.delete_path:
            r = api.req("DELETE", rec.delete_path, token=a.access)
            out.append(f"{n}={r.status_code}")
    res.info("cleanup of tenant A records (best effort; tenants themselves cannot be deleted via API): "
             + ", ".join(out))


# --------------------------------------------------------------------------- #
# Rate limit
# --------------------------------------------------------------------------- #

def rate_limit_check(res: Results, api: Api) -> None:
    wait = seconds_to_next_window(api)
    res.info(f"rate limit: waiting {wait:.0f}s for a fresh 60s window (aligned on the server Date header)")
    time.sleep(max(0.0, wait))
    slug = f"acc-ratelimit-{secrets.token_hex(4)}"
    statuses = []
    last = None
    for _ in range(11):
        last = api.req("POST", "/auth/login", json_body={
            "companySlug": slug, "email": "nobody@example.com", "password": "Wrong-password-1"}, rl_retry=False)
        statuses.append(last.status_code)
    res.check("rate limit: 11 failed logins give 401 x10 then 429",
              statuses == [401] * 10 + [429], f"statuses={statuses}")
    if last is not None and last.status_code == 429:
        res.check("rate limit: 429 uses the standard error envelope",
                  body(last).get("success") is False and err_shape(last)[2] is not None,
                  f"code={err_shape(last)[2]}")


# --------------------------------------------------------------------------- #

def main() -> int:
    ap = argparse.ArgumentParser(description="NexusOS black-box HTTP acceptance suite")
    ap.add_argument("--api", required=True, help="API base URL, e.g. https://api.example.com")
    ap.add_argument("--origin", action="append", default=[], help="allowed frontend origin (repeatable)")
    ap.add_argument("--write-tenants", action="store_true", help="create throwaway tenants and run write checks")
    ap.add_argument("--rate-limit", action="store_true", help="run the login rate-limit check (last)")
    ap.add_argument("--json", help="write results as JSON to this file")
    args = ap.parse_args()

    base = args.api.rstrip("/")
    https = urlparse(base).scheme == "https"
    origins = args.origin or ["https://nexuops.com", "https://nexus-os-omega-two.vercel.app"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    prefix = f"acc-{stamp}-"
    res = Results()
    api = Api(base)
    print(f"NexusOS acceptance against {base}  (write-tenants={args.write_tenants}, rate-limit={args.rate_limit})")

    try:
        read_only(res, api, origins, https)
        if args.write_tenants:
            a, b = Tenant("a", prefix), Tenant("b", prefix)
            res.info(f"tenant prefix {prefix}")
            if register(res, api, a) and register(res, api, b):
                auth_checks(res, api, a, b)
                token_checks(res, api, a)
                # Re-login B (its registration session was logged out above).
                r = login(api, b)
                if r.status_code == 200:
                    b.access = (data(r) or {}).get("accessToken")
                res.check("login tenant B owner", r.status_code == 200, st(r))
                recs, ctx = module_checks(res, api, a, prefix)
                r = api.req("GET", "/crm/customers", token=a.access)
                check_security_headers(res, r, "authenticated GET /crm/customers", https)
                r = api.req("GET", f"/crm/customers/{uuid.uuid4()}", token=a.access)
                res.check("unknown id is 404 for the owner", r.status_code == 404, st(r))
                isolation_checks(res, api, a, b, recs, ctx)
                rbac_and_suspension(res)
                cleanup(res, api, a, recs)
        else:
            res.info("write checks skipped (pass --write-tenants)")
        if args.rate_limit:
            rate_limit_check(res, api)
    except httpx.HTTPError as exc:
        res.check("transport", False, f"{type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 — report, never dump bodies
        res.check("suite crashed", False, f"{type(exc).__name__} at line {exc.__traceback__.tb_lineno if exc.__traceback__ else '?'}")

    if api.rl_waits:
        res.info(f"{api.rl_waits} auth request(s) waited out a rate-limit window left by earlier traffic")
    if api.retries:
        res.info(f"{api.retries} request(s) retried after the server closed the connection (RemoteProtocolError)")
    p, f, n, x = res.count("PASS"), res.count("FAIL"), res.count("NOT TESTABLE"), res.count("N/A")
    print(f"\nSUMMARY: {p} passed, {f} failed, {n} not testable, {x} not applicable")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"api": base, "when": stamp, "passed": p, "failed": f, "notTestable": n,
                       "notApplicable": x, "results": res.items}, fh, indent=2)
    return 1 if f else 0


if __name__ == "__main__":
    sys.exit(main())
