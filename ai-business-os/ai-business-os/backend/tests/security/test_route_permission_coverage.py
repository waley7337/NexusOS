"""SEC-4: every API route is either public on purpose, open to any member of
the tenant on purpose, or guarded by a permission check.

The inventory is built from the live FastAPI app (`app.routes` and each
route's resolved dependency tree), not from grepping decorators, so a guard
added through a shared dependency or a router-level `dependencies=[...]`
is recognised, and a route that forgets its guard is caught.

When this test fails because you added a route:
  * guard it with `require_permission(...)` (or a scoped HR read guard), or
  * if it really is safe for every signed-in member of the tenant, add it to
    `OPEN_TO_TENANT_MEMBERS` with the reason, or
  * if it must work without a session, add it to `PUBLIC`.
Do not add a route to either list to make the test pass without that review.

No database needed: only the route table is inspected.
"""
from __future__ import annotations

import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"
)

import pytest  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402

from app.db.seed import all_permission_names  # noqa: E402
from app.main import app  # noqa: E402

AUTH_DEPENDENCIES = {"get_current_user", "get_current_active_user"}

# Dependency factories whose inner `checker` denies by permission (or role).
GUARD_FACTORIES = {
    "require_permission",
    "require_roles",
    "require_employee_read_access",
    "require_leave_read_access",
    "require_attendance_read_access",
}

# No session at all. Each one has its own control (credentials, a one-time
# token, a refresh token, or a Stripe signature).
PUBLIC: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/health"): "liveness probe",
    ("GET", "/api/v1/ready"): "readiness probe",
    ("POST", "/api/v1/auth/register"): "creates a new tenant; rate limited",
    ("POST", "/api/v1/auth/login"): "credentials; rate limited",
    ("POST", "/api/v1/auth/refresh"): "refresh token in body",
    ("POST", "/api/v1/auth/logout"): "refresh token in body",
    ("POST", "/api/v1/auth/forgot-password"): "rate limited, no enumeration",
    ("POST", "/api/v1/auth/reset-password"): "one-time reset token",
    ("POST", "/api/v1/auth/verify-email"): "one-time verification token",
    ("POST", "/api/v1/webhooks/stripe/platform"): "Stripe signature verified",
    ("POST", "/api/v1/webhooks/stripe/connect"): "Stripe signature verified",
}

# Authenticated, deliberately no module permission: the data is the caller's
# own, or the route authorises per section inside (dashboard, SEC-2).
OPEN_TO_TENANT_MEMBERS: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/auth/me"): "own profile and own permission list",
    ("GET", "/api/v1/dashboard/metrics"): "home screen; per-section checks (SECTION_PERMISSIONS)",
    ("GET", "/api/v1/notifications"): "own inbox; repository filters by company and recipient",
    ("GET", "/api/v1/notifications/unread-count"): "own inbox count",
    ("POST", "/api/v1/notifications/read-all"): "marks own notifications only",
    ("POST", "/api/v1/notifications/{notification_id}/read"): "own notification; 404 otherwise",
}


def _dependency_calls(dependant) -> list:
    calls = []
    for dep in dependant.dependencies:
        if dep.call is not None:
            calls.append(dep.call)
        calls.extend(_dependency_calls(dep))
    return calls


def _is_guard(call) -> bool:
    qualname = getattr(call, "__qualname__", "")
    return any(qualname.startswith(f"{factory}.<locals>.") for factory in GUARD_FACTORIES)


def _inventory() -> list[dict]:
    rows = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        calls = _dependency_calls(route.dependant)
        names = {getattr(c, "__name__", "") for c in calls}
        for method in sorted(route.methods):
            rows.append(
                {
                    "key": (method, route.path),
                    "authenticated": bool(names & AUTH_DEPENDENCIES),
                    "guards": [c for c in calls if _is_guard(c)],
                }
            )
    return rows


INVENTORY = _inventory()


def test_inventory_is_not_empty():
    # Guards against the walker silently finding nothing.
    assert len(INVENTORY) > 100
    assert sum(1 for r in INVENTORY if r["guards"]) > 90


def test_every_authenticated_route_is_guarded_or_explicitly_open():
    unguarded = sorted(
        r["key"]
        for r in INVENTORY
        if r["authenticated"] and not r["guards"] and r["key"] not in OPEN_TO_TENANT_MEMBERS
    )
    assert unguarded == [], (
        "Authenticated routes with no permission check and no review entry: "
        f"{unguarded}. See this module's docstring."
    )


def test_every_unauthenticated_route_is_explicitly_public():
    anonymous = sorted(r["key"] for r in INVENTORY if not r["authenticated"])
    assert anonymous == sorted(PUBLIC), "Unauthenticated routes changed; review PUBLIC."


@pytest.mark.parametrize("key", sorted(OPEN_TO_TENANT_MEMBERS))
def test_open_list_entries_still_exist_and_are_authenticated(key):
    row = next((r for r in INVENTORY if r["key"] == key), None)
    assert row is not None, f"{key} no longer exists; remove it from OPEN_TO_TENANT_MEMBERS"
    assert row["authenticated"], f"{key} lost its authentication dependency"
    assert not row["guards"], f"{key} is now guarded; remove it from OPEN_TO_TENANT_MEMBERS"


def test_route_guards_name_only_catalog_permissions():
    """A typo in `require_permission("...")` denies everyone silently."""
    catalog = set(all_permission_names())
    unknown = set()
    for row in INVENTORY:
        for guard in row["guards"]:
            for cell in guard.__closure__ or ():
                value = cell.cell_contents
                if isinstance(value, tuple) and all(isinstance(v, str) for v in value):
                    unknown.update(p for p in value if "." in p and p not in catalog)
    assert unknown == set()
