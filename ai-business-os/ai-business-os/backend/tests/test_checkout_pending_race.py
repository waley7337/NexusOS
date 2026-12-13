"""DB-1: the payments double-checkout backstop and how a race on it is reported.

The application checks for an existing pending provider payment before it
inserts one, but two concurrent requests can both pass that check. The partial
unique index `ix_payments_company_invoice_pending_provider_uq` (migration
c6d7e8f9a0b1, now also declared on the model) is what actually guarantees one
pending provider payment per invoice. These tests prove that on real
PostgreSQL, and that the checkout service turns the losing insert into a 409
instead of an unhandled 500.

Requires a migrated local test database (as the other API tests do).
"""
from __future__ import annotations

import os

os.environ.setdefault(
    "DATABASE_URL",
    os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus"),
)
os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")

import asyncio
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.exceptions import ConflictError
from app.main import app
from app.models.enums import PaymentProviderKind, ProviderConnectionStatus
from app.models.finance import Invoice, Payment
from app.models.payments import PaymentProviderAccount
from app.payments.tenant import checkout_service as checkout_module
from app.repositories.payments import PaymentRepository
from app.services.payment_service import PaymentService

DB_URL = os.environ["DATABASE_URL"]
PENDING_INDEX = "ix_payments_company_invoice_pending_provider_uq"


def _sent_invoice() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Register a company and create a sent invoice. Returns (company, user, invoice) ids."""
    with TestClient(app) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "companyName": "Race Co",
                "firstName": "Race",
                "lastName": "Tester",
                "email": f"race-{uuid.uuid4().hex}@checkoutrace.example.com",
                "password": "CheckoutRace1234",
            },
        )
        assert reg.status_code == 201, reg.text
        data = reg.json()["data"]
        headers = {"Authorization": f"Bearer {data['accessToken']}"}
        customer = client.post(
            "/api/v1/crm/customers", headers=headers,
            json={"companyName": "Race Customer", "status": "active"},
        )
        assert customer.status_code == 201, customer.text
        today = date.today()
        invoice = client.post(
            "/api/v1/finance/invoices", headers=headers,
            json={
                "invoiceNumber": f"RC-{uuid.uuid4().hex[:10]}",
                "customerId": customer.json()["data"]["id"],
                "issueDate": today.isoformat(),
                "dueDate": (today + timedelta(days=14)).isoformat(),
                "currency": "USD",
                "tax": "0.00",
                "items": [{"description": "Item", "quantity": "1", "unitPrice": "80.00"}],
            },
        )
        assert invoice.status_code == 201, invoice.text
        invoice_id = invoice.json()["data"]["id"]
        sent = client.post(f"/api/v1/finance/invoices/{invoice_id}/send", headers=headers)
        assert sent.status_code == 200, sent.text
        user = data["user"]
        return uuid.UUID(user["companyId"]), uuid.UUID(user["id"]), uuid.UUID(invoice_id)


async def _race(company_id: uuid.UUID, user_id: uuid.UUID, invoice_id: uuid.UUID):
    engine = create_async_engine(DB_URL, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as s:
            account = PaymentProviderAccount(
                company_id=company_id,
                provider=PaymentProviderKind.STRIPE,
                external_account_id=f"acct_race_{uuid.uuid4().hex[:12]}",
                connection_status=ProviderConnectionStatus.ACTIVE,
                charges_enabled=True,
            )
            s.add(account)
            await s.commit()
            account_id = account.id

        both_read = asyncio.Barrier(2)

        async def attempt(n: int):
            async with factory() as s:
                repo = PaymentRepository(s, company_id=company_id, user_id=user_id)
                original = repo.find_pending_provider_for_invoice

                async def read_then_wait(inv_id):
                    # Both requests complete the application-level check
                    # before either inserts: the race the index must stop.
                    result = await original(inv_id)
                    await both_read.wait()
                    return result

                repo.find_pending_provider_for_invoice = read_then_wait
                invoice = await s.get(Invoice, invoice_id)
                try:
                    await PaymentService(repo).create_pending_provider_payment(
                        invoice=invoice, amount=Decimal("80.00"), currency="USD",
                        provider_account_id=account_id, idempotency_key=f"race-{n}",
                    )
                    await s.commit()
                    return "created"
                except IntegrityError as exc:
                    await s.rollback()
                    return exc

        outcomes = await asyncio.gather(attempt(1), attempt(2))

        async with factory() as s:
            pending = (
                await s.execute(
                    select(func.count()).select_from(Payment).where(
                        Payment.invoice_id == invoice_id,
                        text("source = 'PROVIDER' AND status = 'PENDING' AND deleted_at IS NULL"),
                    )
                )
            ).scalar_one()
        return outcomes, pending
    finally:
        await engine.dispose()


def test_concurrent_pending_provider_payments_are_stopped_by_the_index():
    company_id, user_id, invoice_id = _sent_invoice()
    outcomes, pending = asyncio.run(_race(company_id, user_id, invoice_id))

    assert pending == 1, f"expected exactly one pending provider payment, found {pending}"
    assert outcomes.count("created") == 1, outcomes
    loser = next(o for o in outcomes if o != "created")
    assert isinstance(loser, IntegrityError)
    assert PENDING_INDEX in str(loser.orig)


def _service_with(create_side_effect):
    service = checkout_module.TenantInvoiceCheckoutService.__new__(
        checkout_module.TenantInvoiceCheckoutService
    )
    service.db = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), flush=AsyncMock())
    service.company_id = uuid.uuid4()
    service.user_id = uuid.uuid4()
    service.providers = MagicMock(
        require_chargeable_stripe=AsyncMock(
            return_value=SimpleNamespace(id=uuid.uuid4(), external_account_id="acct_x")
        )
    )
    service.payments = MagicMock(find_pending_provider_for_invoice=AsyncMock(return_value=None))
    invoice = SimpleNamespace(id=uuid.uuid4())
    service.authority = MagicMock(
        outstanding_for_checkout=AsyncMock(return_value=(invoice, Decimal("80.00"), "USD")),
        create_pending_provider_payment=AsyncMock(side_effect=create_side_effect),
    )
    return service


def _integrity_error(message: str) -> IntegrityError:
    return IntegrityError("INSERT INTO payments ...", {}, Exception(message))


def test_losing_the_race_returns_conflict_not_server_error(monkeypatch):
    monkeypatch.setattr(checkout_module, "require_tenant_payments_enabled", lambda: "sk_test_x")
    service = _service_with(
        _integrity_error(f'duplicate key value violates unique constraint "{PENDING_INDEX}"')
    )

    with pytest.raises(ConflictError) as raised:
        asyncio.run(service.create_checkout(invoice_id=uuid.uuid4(), idempotency_key="k"))

    assert raised.value.details == {"reason": "checkout_already_pending"}
    service.db.rollback.assert_awaited_once()


def test_other_integrity_errors_are_not_hidden(monkeypatch):
    monkeypatch.setattr(checkout_module, "require_tenant_payments_enabled", lambda: "sk_test_x")
    service = _service_with(
        _integrity_error('insert or update on table "payments" violates foreign key constraint')
    )

    with pytest.raises(IntegrityError):
        asyncio.run(service.create_checkout(invoice_id=uuid.uuid4(), idempotency_key="k"))
    service.db.rollback.assert_not_awaited()
