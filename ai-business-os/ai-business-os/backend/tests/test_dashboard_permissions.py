"""SEC-2 regression: /dashboard/metrics must not show a role data that the
module's own read endpoint denies it.

Before the fix the endpoint required authentication only, so the seeded
Employee and Viewer roles could read outstanding receivables, cash collected
this month and company headcount, while /finance/invoices (403) and
/hr/employees (403 for Viewer) denied them the same information.

Each section, and in CRM and Projects each figure, is now included only for
callers holding a permission that already grants the same data elsewhere
(`SECTION_PERMISSIONS` in `app/api/v1/dashboard.py`). The endpoint itself
stays open to every active user, because it is the home screen.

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

_EMAIL_DOMAIN = "dashpermtest.example.com"
_METRICS_URL = "/api/v1/dashboard/metrics"
_PASSWORD = "Dashboard1234!"

ALL_FIELDS = {
    "finance": {
        "openInvoiceCount", "overdueInvoiceCount", "outstandingAmount",
        "collectedThisMonth", "collectedPaymentCount",
    },
    "crm": {"customerCount", "openLeadCount", "openDealCount"},
    "projects": {"activeProjectCount", "totalProjectCount", "openTaskCount", "overdueTaskCount"},
    "hr": {"employeeCount"},
    "inventory": {"lowStockCount"},
}

# What each seeded role may see, derived from the module read permissions it
# holds in app/db/seed.py (see the module docstring above).
EXPECTED = {
    "Owner": ALL_FIELDS,
    "Admin": ALL_FIELDS,
    # finance.view + invoices.read, customers/leads/deals.*, projects.*,
    # tasks.*, inventory.read; employees.read_team only, so no company headcount.
    "Manager": {k: v for k, v in ALL_FIELDS.items() if k != "hr"},
    # customers.read, leads.read, projects.read, tasks.*; nothing in finance,
    # HR list or inventory.
    "Employee": {
        "crm": {"customerCount", "openLeadCount"},
        "projects": ALL_FIELDS["projects"],
    },
    # reports.view exposes CRM and inventory aggregates via /reports/summary;
    # projects.read + tasks.read; no employees.read. No finance permission, so
    # no finance section (SEC-4: reports.view no longer grants money).
    "Viewer": {k: v for k, v in ALL_FIELDS.items() if k not in ("hr", "finance")},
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
                    for table in ("invoice_items", "invoices", "customers"):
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
            "companyName": f"DashPerm {tag}", "firstName": "Dash", "lastName": "Perm",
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


def _metrics_as(client: TestClient, role: str, *, seed_invoice: str | None = None) -> tuple[dict, dict]:
    owner = _register(client, role.lower())
    if seed_invoice:
        _sent_invoice(client, owner["headers"], seed_invoice)
    _set_user_role(owner["user"]["id"], role)
    headers = _login(client, owner)
    res = client.get(_METRICS_URL, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["data"], headers


@pytest.mark.parametrize("role", list(EXPECTED))
def test_each_role_sees_exactly_its_permitted_sections(client: TestClient, role: str):
    data, _ = _metrics_as(client, role)
    sections = {k: set(v) for k, v in data.items() if k not in ("asOf", "monthStart")}
    assert sections == {k: set(v) for k, v in EXPECTED[role].items()}


def test_employee_gets_no_monetary_or_headcount_figures(client: TestClient):
    data, headers = _metrics_as(client, "Employee", seed_invoice="12345.67")
    assert "finance" not in data
    assert "hr" not in data
    assert "inventory" not in data
    assert "12345.67" not in str(data)
    # Consistent with the module endpoints that deny the same data.
    assert client.get("/api/v1/finance/invoices", headers=headers).status_code == 403
    assert client.get("/api/v1/reports/summary", headers=headers).status_code == 403


def test_viewer_gets_no_headcount(client: TestClient):
    data, headers = _metrics_as(client, "Viewer")
    assert "hr" not in data
    assert client.get("/api/v1/hr/employees", headers=headers).status_code == 403


def test_permitted_role_sees_own_tenant_figures(client: TestClient):
    data, _ = _metrics_as(client, "Manager", seed_invoice="250.00")
    assert data["finance"]["openInvoiceCount"] == 1
    assert data["finance"]["outstandingAmount"] in ("250.00", "250")
    assert data["crm"]["customerCount"] == 1


def test_restricted_role_never_sees_other_tenant_data(client: TestClient):
    tenant_a = _register(client, "tenanta")
    _sent_invoice(client, tenant_a["headers"], "999.00")

    # Viewer no longer has a finance section (SEC-4); check finance isolation
    # with a role that has one, and keep Viewer for the remaining figures.
    data, _ = _metrics_as(client, "Manager")
    assert data["finance"]["openInvoiceCount"] == 0
    assert data["finance"]["outstandingAmount"] in ("0", "0.00")
    assert data["crm"]["customerCount"] == 0
    assert "999" not in str(data)

    data, _ = _metrics_as(client, "Viewer")
    assert "finance" not in data
    assert data["crm"]["customerCount"] == 0
    assert "999" not in str(data)
