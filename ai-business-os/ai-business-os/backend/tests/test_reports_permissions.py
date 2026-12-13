"""SEC-4 regression: finance figures in reports require a finance permission.

Before the fix, `GET /reports/summary` returned invoice totals by status and
net payments collected to anyone holding `reports.view`. The seeded Viewer
role holds `reports.view` but no finance permission, and `/finance/invoices`
denies it (403), so Viewer read the same money through the report. The
dashboard (SEC-2) inherited that by listing `reports.view` for finance, and
the assistant's `reports_summary` tool had the same gap.

Now the finance section is included only for holders of a permission in
`FINANCE_AGGREGATE_PERMISSIONS` (`finance.view` or `invoices.read`); for
anyone else it is omitted and its queries are not run. `reports.view` still
gates the endpoint and still grants the CRM and inventory counts.

Real HTTP API, real PostgreSQL; roles are the per-company defaults created
at registration (`app/db/seed.py:DEFAULT_ROLES`).
"""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TEST_DB = os.environ.get("TEST_DATABASE_URL", os.environ["DATABASE_URL"])
pytestmark = pytest.mark.skipif(
    os.environ.get("SKIP_DB_TESTS") == "1", reason="database not available"
)

from app.main import app  # noqa: E402

_EMAIL_DOMAIN = "reportpermtest.example.com"
_SUMMARY = "/api/v1/reports/summary"
_METRICS = "/api/v1/dashboard/metrics"
_PASSWORD = "Reports1234!"

# Report sections per seeded role (None = 403).
EXPECTED_REPORT_SECTIONS: dict[str, set[str] | None] = {
    "Owner": {"period", "finance", "crm", "inventory"},
    "Admin": {"period", "finance", "crm", "inventory"},
    # reports.view + finance.view + invoices.read
    "Manager": {"period", "finance", "crm", "inventory"},
    # reports.view, no finance permission
    "Viewer": {"period", "crm", "inventory"},
    # no reports.view
    "Employee": None,
}


@pytest.fixture(scope="module", autouse=True)
def _cleanup_module_data():
    yield
    import asyncio

    from sqlalchemy import delete, select, text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models import (
        AuditLog, AuthToken, Company, Role, Session, User, role_permissions, user_roles,
    )

    async def _sweep():
        engine = create_async_engine(TEST_DB, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                user_ids = (
                    await db.execute(select(User.id).where(User.email.like(f"%@{_EMAIL_DOMAIN}")))
                ).scalars().all()
                company_ids = (
                    await db.execute(select(User.company_id).where(User.id.in_(user_ids)))
                ).scalars().all()
                role_ids = (
                    await db.execute(select(Role.id).where(Role.company_id.in_(company_ids)))
                ).scalars().all()
                if company_ids:
                    params = {"cids": [str(c) for c in company_ids]}
                    for table in ("notifications", "invoice_items", "invoices", "customers"):
                        await db.execute(
                            text(f"DELETE FROM {table} WHERE company_id = ANY(CAST(:cids AS uuid[]))"),
                            params,
                        )
                    await db.execute(delete(AuditLog).where(AuditLog.company_id.in_(company_ids)))
                if user_ids:
                    await db.execute(delete(Session).where(Session.user_id.in_(user_ids)))
                    await db.execute(delete(AuthToken).where(AuthToken.user_id.in_(user_ids)))
                    await db.execute(user_roles.delete().where(user_roles.c.user_id.in_(user_ids)))
                if role_ids:
                    await db.execute(role_permissions.delete().where(role_permissions.c.role_id.in_(role_ids)))
                    await db.execute(delete(Role).where(Role.id.in_(role_ids)))
                if user_ids:
                    await db.execute(delete(User).where(User.id.in_(user_ids)))
                if company_ids:
                    await db.execute(delete(Company).where(Company.id.in_(company_ids)))
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(_sweep())


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _register(client: TestClient, tag: str) -> dict:
    email = f"{tag}-{os.urandom(4).hex()}@{_EMAIL_DOMAIN}"
    res = client.post(
        "/api/v1/auth/register",
        json={
            "companyName": f"RepPerm {tag}", "firstName": "Rep", "lastName": "Perm",
            "email": email, "password": _PASSWORD,
        },
    )
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    return {
        "email": email,
        "user": data["user"],
        "headers": {"Authorization": f"Bearer {data['accessToken']}"},
    }


def _set_user_role(user_id: str, role_name: str) -> None:
    import asyncio

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.orm import selectinload
    from sqlalchemy.pool import NullPool

    from app.models import Role, User

    async def _run():
        engine = create_async_engine(TEST_DB, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                user = (
                    await db.execute(
                        select(User).where(User.id == uuid.UUID(user_id)).options(selectinload(User.roles))
                    )
                ).scalar_one()
                role = (
                    await db.execute(
                        select(Role).where(Role.company_id == user.company_id, Role.name == role_name)
                    )
                ).scalar_one()
                user.roles = [role]
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def _login(client: TestClient, account: dict) -> dict:
    res = client.post(
        "/api/v1/auth/login",
        json={
            "email": account["email"], "password": _PASSWORD,
            "companySlug": account["user"]["companySlug"],
        },
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['data']['accessToken']}"}


def _sent_invoice(client: TestClient, headers: dict, amount: str) -> None:
    res = client.post(
        "/api/v1/crm/customers", headers=headers,
        json={"companyName": f"Cust-{os.urandom(3).hex()}", "email": f"{os.urandom(4).hex()}@cust.example.com",
              "status": "active"},
    )
    assert res.status_code == 201, res.text
    customer_id = res.json()["data"]["id"]
    res = client.post(
        "/api/v1/finance/invoices", headers=headers,
        json={
            "invoiceNumber": f"INV-{os.urandom(3).hex()}", "customerId": customer_id,
            "issueDate": date.today().isoformat(),
            "dueDate": (date.today() + timedelta(days=30)).isoformat(),
            "currency": "USD", "tax": "0.00",
            "items": [{"description": "Service", "quantity": "1", "unitPrice": amount}],
        },
    )
    assert res.status_code == 201, res.text
    res = client.post(f"/api/v1/finance/invoices/{res.json()['data']['id']}/send", headers=headers)
    assert res.status_code == 200, res.text


def _account_as(client: TestClient, role: str, *, seed_invoice: str | None = None) -> tuple[dict, dict]:
    """Register a tenant (as its Owner), optionally seed a sent invoice, then
    switch that user to `role` and log in again so the new role applies."""
    owner = _register(client, role.lower())
    if seed_invoice:
        _sent_invoice(client, owner["headers"], seed_invoice)
    if role != "Owner":
        _set_user_role(owner["user"]["id"], role)
    return owner, _login(client, owner)


# ---------------------------------------------------------------------------
# /reports/summary
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("role", list(EXPECTED_REPORT_SECTIONS))
def test_each_role_gets_exactly_its_report_sections(client: TestClient, role: str):
    _, headers = _account_as(client, role)
    res = client.get(_SUMMARY, headers=headers)
    expected = EXPECTED_REPORT_SECTIONS[role]
    if expected is None:
        assert res.status_code == 403, res.text
        return
    assert res.status_code == 200, res.text
    assert set(res.json()["data"]) == expected


def test_viewer_report_carries_no_money(client: TestClient):
    _, headers = _account_as(client, "Viewer", seed_invoice="4321.09")
    res = client.get(_SUMMARY, headers=headers)
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert "finance" not in data
    assert "4321" not in res.text
    # Non-finance figures are still the tenant's real numbers.
    assert data["crm"]["customerCount"] == 1
    # Consistent with the module endpoint that denies the same data.
    assert client.get("/api/v1/finance/invoices", headers=headers).status_code == 403


def test_finance_role_sees_own_tenant_figures(client: TestClient):
    _, headers = _account_as(client, "Manager", seed_invoice="250.00")
    data = client.get(_SUMMARY, headers=headers).json()["data"]
    sent = data["finance"]["invoicesByStatus"]["sent"]
    assert sent["count"] == 1
    assert sent["totalAmount"] in ("250.00", "250")


def test_tenant_isolation_unchanged_for_finance_and_non_finance_roles(client: TestClient):
    tenant_a = _register(client, "tenanta")
    _sent_invoice(client, tenant_a["headers"], "999.00")

    _, manager_b = _account_as(client, "Manager")
    data = client.get(_SUMMARY, headers=manager_b).json()["data"]
    assert data["finance"]["invoicesByStatus"] == {}
    assert data["finance"]["paymentsCollected"] == {"count": 0, "netPaid": "0"}
    assert data["crm"]["customerCount"] == 0

    _, viewer_b = _account_as(client, "Viewer")
    res = client.get(_SUMMARY, headers=viewer_b)
    assert "finance" not in res.json()["data"]
    assert res.json()["data"]["crm"]["customerCount"] == 0
    assert "999" not in res.text


# ---------------------------------------------------------------------------
# /dashboard/metrics follows the same rule (it listed reports.view for finance)
# ---------------------------------------------------------------------------

def test_viewer_dashboard_has_no_finance_section(client: TestClient):
    _, headers = _account_as(client, "Viewer", seed_invoice="4321.09")
    res = client.get(_METRICS, headers=headers)
    assert res.status_code == 200, res.text
    assert "finance" not in res.json()["data"]
    assert "4321" not in res.text


def test_manager_dashboard_keeps_finance_section(client: TestClient):
    _, headers = _account_as(client, "Manager", seed_invoice="250.00")
    data = client.get(_METRICS, headers=headers).json()["data"]
    assert data["finance"]["openInvoiceCount"] == 1


# ---------------------------------------------------------------------------
# Assistant tool `reports_summary` (gated by reports.view, like the endpoint)
# ---------------------------------------------------------------------------

def _run_reports_tool(company_id: str, permissions: set[str]) -> dict:
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.dependencies.auth import CurrentUser
    from app.services.ai_tools import tool_registry

    tool = tool_registry.get("reports_summary")
    user = CurrentUser(
        id=uuid.uuid4(), company_id=uuid.UUID(company_id), role="custom",
        permissions=frozenset(permissions),
    )

    async def _run():
        engine = create_async_engine(TEST_DB, poolclass=NullPool)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                return await tool.executor({}, db, user)
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def test_assistant_report_tool_omits_finance_without_finance_permission(client: TestClient):
    owner = _register(client, "aitool")
    _sent_invoice(client, owner["headers"], "777.00")
    company_id = owner["user"]["companyId"]

    restricted = _run_reports_tool(company_id, {"ai.use", "reports.view"})
    assert "finance_invoices" not in restricted
    assert "777" not in str(restricted)
    assert restricted["crm"]["customers"] == 1

    permitted = _run_reports_tool(company_id, {"ai.use", "reports.view", "finance.view"})
    assert permitted["finance_invoices"]


# ---------------------------------------------------------------------------
# Routes classified "open to any tenant member" stay open to the lowest role
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("role", ["Viewer", "Employee"])
def test_open_routes_still_serve_the_lowest_roles(client: TestClient, role: str):
    _, headers = _account_as(client, role)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    assert client.get(_METRICS, headers=headers).status_code == 200
    assert client.get("/api/v1/notifications", headers=headers).status_code == 200
    assert client.get("/api/v1/notifications/unread-count", headers=headers).status_code == 200
    assert client.post("/api/v1/notifications/read-all", headers=headers).status_code == 200
