"""Reports API — integration tests.

Covers: summary endpoint, date filters, tenant isolation, empty dataset,
metric presence/absence, no sensitive data in response.
Requires a running PostgreSQL database. Skip with SKIP_DB_TESTS=1.
"""
from __future__ import annotations

import os
from datetime import date, timedelta

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"
)

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.skipif(
    os.environ.get("SKIP_DB_TESTS") == "1", reason="database not available"
)

from app.main import app  # noqa: E402

_EMAIL_DOMAIN = "reportsapitest.example.com"
_SUMMARY = "/api/v1/reports/summary"
_CUSTOMERS = "/api/v1/crm/customers"
_INVOICES = "/api/v1/finance/invoices"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _unique_email(tag: str) -> str:
    return f"{tag}-{os.urandom(4).hex()}@{_EMAIL_DOMAIN}"


def _register(client: TestClient, tag: str) -> dict:
    email = _unique_email(tag)
    password = "Reports1234!"
    res = client.post(
        "/api/v1/auth/register",
        json={
            "companyName": f"RepCo {tag}",
            "firstName": "Rep",
            "lastName": tag.title(),
            "email": email,
            "password": password,
        },
    )
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    return {
        "email": email,
        "password": password,
        "token": data["accessToken"],
        "user": data["user"],
        "headers": {"Authorization": f"Bearer {data['accessToken']}"},
    }


def _make_customer(client: TestClient, headers: dict) -> str:
    name = f"Cust-{os.urandom(3).hex()}"
    email = f"{os.urandom(4).hex()}@customer.example.com"
    res = client.post(
        _CUSTOMERS, headers=headers,
        json={"companyName": name, "email": email},
    )
    assert res.status_code == 201, res.text
    return res.json()["data"]["id"]


# ---------------------------------------------------------------------------
# Summary endpoint
# ---------------------------------------------------------------------------

class TestReportsSummary:
    def test_summary_returns_200(self, client: TestClient):
        user = _register(client, "rs-basic")
        res = client.get(_SUMMARY, headers=user["headers"])
        assert res.status_code == 200, res.text

    def test_summary_has_expected_sections(self, client: TestClient):
        user = _register(client, "rs-shape")
        res = client.get(_SUMMARY, headers=user["headers"])
        assert res.status_code == 200
        data = res.json()["data"]
        # Contract of GET /reports/summary (app/api/v1/reports.py), unchanged since 0fab09a.
        assert set(data) == {"period", "finance", "crm", "inventory"}
        assert set(data["period"]) == {"fromDate", "toDate"}
        assert set(data["finance"]) == {"invoicesByStatus", "paymentsCollected"}
        assert set(data["finance"]["paymentsCollected"]) == {"count", "netPaid"}
        assert set(data["crm"]) == {"customerCount", "openLeadCount", "openDealCount"}
        assert set(data["inventory"]) == {"lowStockCount"}
        # Default period is the last 30 days ending today.
        assert data["period"]["toDate"] == date.today().isoformat()
        assert data["period"]["fromDate"] == (date.today() - timedelta(days=30)).isoformat()

    def test_empty_tenant_returns_valid_summary(self, client: TestClient):
        """A brand-new company with no data should return all-zero summary, not error."""
        user = _register(client, "rs-empty")
        res = client.get(_SUMMARY, headers=user["headers"])
        assert res.status_code == 200
        data = res.json()["data"]
        # All keys present and zero / empty, not missing
        assert data["finance"]["invoicesByStatus"] == {}
        assert data["finance"]["paymentsCollected"] == {"count": 0, "netPaid": "0"}
        assert data["crm"] == {"customerCount": 0, "openLeadCount": 0, "openDealCount": 0}
        assert data["inventory"] == {"lowStockCount": 0}

    def test_date_filter_applies(self, client: TestClient):
        user = _register(client, "rs-date")
        today = date.today().isoformat()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        future = (date.today() + timedelta(days=30)).isoformat()

        # Empty range in far future — should still return 200 with empty data
        res = client.get(
            f"{_SUMMARY}?fromDate={future}&toDate={future}",
            headers=user["headers"],
        )
        assert res.status_code == 200

    def test_invalid_date_format_rejected(self, client: TestClient):
        user = _register(client, "rs-invdate")
        res = client.get(
            f"{_SUMMARY}?fromDate=not-a-date",
            headers=user["headers"],
        )
        assert res.status_code == 422

    def test_unauthenticated_rejected(self, client: TestClient):
        res = client.get(_SUMMARY)
        assert res.status_code == 401

    def test_no_sensitive_data_in_response(self, client: TestClient):
        user = _register(client, "rs-sec")
        res = client.get(_SUMMARY, headers=user["headers"])
        raw = res.text
        sensitive = ["DATABASE_URL", "SECRET_KEY", "password", "apiKey",
                     "OPENAI_API_KEY", "RESEND_API_KEY"]
        for key in sensitive:
            assert key not in raw, f"Sensitive key '{key}' found in reports response"


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------

class TestReportsTenantIsolation:
    def test_reports_scoped_to_own_company(self, client: TestClient):
        """Two companies should see different data in their summaries."""
        user_a = _register(client, "rt-a")
        user_b = _register(client, "rt-b")

        # A creates a customer; B should not see A's CRM data in B's summary
        _make_customer(client, user_a["headers"])

        summary_a = client.get(_SUMMARY, headers=user_a["headers"]).json()["data"]
        summary_b = client.get(_SUMMARY, headers=user_b["headers"]).json()["data"]

        # A has exactly its one customer; B sees none of it.
        assert summary_a["crm"]["customerCount"] == 1
        assert summary_b["crm"]["customerCount"] == 0

    def test_no_cross_tenant_invoice_leakage(self, client: TestClient):
        """Invoice totals from tenant A must not appear in tenant B's report."""
        user_a = _register(client, "rt-inv-a")
        user_b = _register(client, "rt-inv-b")

        # Create an invoice for A
        cust_id = _make_customer(client, user_a["headers"])
        inv = client.post(
            _INVOICES,
            headers=user_a["headers"],
            json={
                "customerId": cust_id,
                "invoiceNumber": f"INV-{os.urandom(4).hex()}",
                "issueDate": date.today().isoformat(),
                "dueDate": (date.today() + timedelta(days=30)).isoformat(),
                "items": [{"description": "Test", "quantity": 1, "unitPrice": "500.00"}],
            },
        )
        assert inv.status_code == 201, inv.text

        summary_a = client.get(_SUMMARY, headers=user_a["headers"]).json()["data"]
        summary_b = client.get(_SUMMARY, headers=user_b["headers"]).json()["data"]

        # A has at least one invoice; B should have zero
        invoices_a = sum(
            v["count"] for v in summary_a["finance"]["invoicesByStatus"].values()
        )
        assert invoices_a == 1
        assert summary_a["finance"]["invoicesByStatus"]["draft"]["totalAmount"] == "500.00"
        assert summary_b["finance"]["invoicesByStatus"] == {}

    def test_no_cross_tenant_leakage_in_payments_pipeline_and_stock(self, client: TestClient):
        """Every tenant-scoped figure in the summary, not only customers and
        invoices: completed payments, open leads, open deals and low stock.

        Without this, removing `company_id` from any of those four queries in
        app/api/v1/reports.py left the whole suite green (mutation-tested)."""
        user_a = _register(client, "rt-all-a")
        user_b = _register(client, "rt-all-b")
        h = user_a["headers"]

        customer_id = _make_customer(client, h)

        # Completed payment of 25.00 against a sent invoice.
        inv = client.post(
            _INVOICES,
            headers=h,
            json={
                "customerId": customer_id,
                "invoiceNumber": f"INV-{os.urandom(4).hex()}",
                "issueDate": date.today().isoformat(),
                "dueDate": (date.today() + timedelta(days=30)).isoformat(),
                "currency": "USD",
                "items": [{"description": "Test", "quantity": 1, "unitPrice": "100.00"}],
            },
        )
        assert inv.status_code == 201, inv.text
        invoice_id = inv.json()["data"]["id"]
        sent = client.post(f"{_INVOICES}/{invoice_id}/send", headers=h)
        assert sent.status_code == 200, sent.text
        paid = client.post(
            f"{_INVOICES}/{invoice_id}/payments",
            headers={**h, "Idempotency-Key": f"rpt-{os.urandom(6).hex()}"},
            json={
                "amount": "25.00",
                "currency": "USD",
                "paymentDate": date.today().isoformat(),
                "paymentMethod": "bank_transfer",
            },
        )
        assert paid.status_code == 201, paid.text

        # One open lead, and one open deal on it.
        lead = client.post("/api/v1/crm/leads", headers=h, json={"customerId": customer_id})
        assert lead.status_code == 201, lead.text
        deal = client.post(
            "/api/v1/crm/deals",
            headers=h,
            json={"leadId": lead.json()["data"]["id"], "value": "1000.00"},
        )
        assert deal.status_code == 201, deal.text

        # One stock row at quantity 0 <= minimum 0 (low stock).
        product = client.post(
            "/api/v1/inventory/products",
            headers=h,
            json={"sku": f"SKU-{os.urandom(3).hex()}", "name": "Isolation probe"},
        )
        assert product.status_code == 201, product.text
        warehouse = client.post(
            "/api/v1/inventory/warehouses", headers=h, json={"name": f"WH-{os.urandom(3).hex()}"}
        )
        assert warehouse.status_code == 201, warehouse.text
        stock = {
            "productId": product.json()["data"]["id"],
            "warehouseId": warehouse.json()["data"]["id"],
        }
        for delta in ("1", "-1"):
            adjusted = client.post(
                "/api/v1/inventory/stock/adjust",
                headers=h,
                json={**stock, "delta": delta, "reason": "isolation test"},
            )
            assert adjusted.status_code in (200, 201), adjusted.text

        summary_a = client.get(_SUMMARY, headers=h).json()["data"]
        summary_b = client.get(_SUMMARY, headers=user_b["headers"]).json()["data"]

        assert summary_a["finance"]["paymentsCollected"] == {"count": 1, "netPaid": "25.00"}
        assert summary_a["crm"]["openLeadCount"] == 1
        assert summary_a["crm"]["openDealCount"] == 1
        assert summary_a["inventory"]["lowStockCount"] == 1

        assert summary_b["finance"]["paymentsCollected"] == {"count": 0, "netPaid": "0"}
        assert summary_b["crm"] == {"customerCount": 0, "openLeadCount": 0, "openDealCount": 0}
        assert summary_b["inventory"] == {"lowStockCount": 0}
