"""Finance: invoices + items, expenses, payments.
Money is NUMERIC — never float."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint, Date, DateTime, Enum, ForeignKey, ForeignKeyConstraint, Index, Numeric, String,
    Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TenantBusinessMixin
from app.models.enums import (
    InvoiceStatus,
    PaymentMethod,
    PaymentProviderKind,
    PaymentSource,
    PaymentStatus,
)

if TYPE_CHECKING:
    from app.models.crm import Customer
    from app.models.payments import PaymentProviderAccount


class Invoice(Base, TenantBusinessMixin):
    __tablename__ = "invoices"
    __table_args__ = (
        Index(
            "ix_invoices_company_number_active_uq", "company_id", "invoice_number",
            unique=True, postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_invoices_company_status", "company_id", "status"),
        Index("ix_invoices_company_due", "company_id", "due_date"),
        ForeignKeyConstraint(
            ["customer_id", "company_id"], ["customers.id", "customers.company_id"],
            name="fk_invoices_customer_id_tenant_scoped", ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "company_id", name="uq_invoices_id_company"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    invoice_number: Mapped[str] = mapped_column(String(40), nullable=False)
    issue_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus, native_enum=False, length=20),
        default=InvoiceStatus.DRAFT, nullable=False,
    )
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    tax: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    customer: Mapped["Customer"] = relationship(foreign_keys=[customer_id])
    items: Mapped[list["InvoiceItem"]] = relationship(
        back_populates="invoice", foreign_keys="InvoiceItem.invoice_id"
    )
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="invoice", foreign_keys="Payment.invoice_id"
    )


class InvoiceItem(Base, TenantBusinessMixin):
    __tablename__ = "invoice_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["invoice_id", "company_id"], ["invoices.id", "invoices.company_id"],
            name="fk_invoice_items_invoice_id_tenant_scoped", ondelete="CASCADE",
        ),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=1, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)

    invoice: Mapped["Invoice"] = relationship(
        back_populates="items", foreign_keys=[invoice_id]
    )


class Expense(Base, TenantBusinessMixin):
    __tablename__ = "expenses"
    __table_args__ = (
        Index("ix_expenses_company_date", "company_id", "date"),
        ForeignKeyConstraint(
            ["paid_by", "company_id"], ["users.id", "users.company_id"],
            name="fk_expenses_paid_by_tenant_scoped", ondelete="SET NULL",
        ),
    )

    category: Mapped[str] = mapped_column(String(100), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    paid_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class Payment(Base, TenantBusinessMixin):
    __tablename__ = "payments"
    __table_args__ = (
        Index("ix_payments_company_status", "company_id", "status"),
        Index("ix_payments_company_payment_date_id", "company_id", "payment_date", "id"),
        Index(
            "ix_payments_company_invoice_payment_date_id_active",
            "company_id",
            "invoice_id",
            "payment_date",
            "id",
            postgresql_where=text("deleted_at IS NULL AND is_active = true"),
        ),
        ForeignKeyConstraint(
            ["invoice_id", "company_id"], ["invoices.id", "invoices.company_id"],
            name="fk_payments_invoice_id_tenant_scoped", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["provider_account_id", "company_id"],
            ["payment_provider_accounts.id", "payment_provider_accounts.company_id"],
            name="fk_payments_provider_account_id_tenant_scoped",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_payments_provider_payment_id_uq",
            "provider",
            "provider_payment_id",
            unique=True,
            postgresql_where=text("provider_payment_id IS NOT NULL"),
        ),
        # Database backstops for Stripe Checkout, created by migration
        # c6d7e8f9a0b1. Declared here so autogenerate never proposes dropping
        # them: at most one pending provider payment per invoice, and one
        # payment row per Checkout session.
        Index(
            "ix_payments_company_invoice_pending_provider_uq",
            "company_id",
            "invoice_id",
            unique=True,
            postgresql_where=text(
                "source = 'PROVIDER' AND status = 'PENDING' "
                "AND deleted_at IS NULL AND is_active = true"
            ),
        ),
        Index(
            "ix_payments_provider_checkout_session_id_uq",
            "provider",
            "provider_checkout_session_id",
            unique=True,
            postgresql_where=text("provider_checkout_session_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["created_by", "company_id"], ["users.id", "users.company_id"],
            name="fk_payments_created_by_tenant_scoped", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by", "company_id"], ["users.id", "users.company_id"],
            name="fk_payments_updated_by_tenant_scoped", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["confirmed_by", "company_id"], ["users.id", "users.company_id"],
            name="fk_payments_confirmed_by_tenant_scoped", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["refunded_by", "company_id"], ["users.id", "users.company_id"],
            name="fk_payments_refunded_by_tenant_scoped", ondelete="RESTRICT",
        ),
        CheckConstraint("amount <> 'NaN'::numeric AND amount > 0", name="payment_amount_positive"),
        CheckConstraint(
            "refunded_amount <> 'NaN'::numeric AND refunded_amount >= 0 AND refunded_amount <= amount",
            name="payment_refund_bounds",
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="payment_currency_format"),
        CheckConstraint(
            "(status = 'REFUNDED' AND refunded_amount = amount) OR status <> 'REFUNDED'",
            name="payment_refunded_is_full",
        ),
        CheckConstraint(
            "(status IN ('COMPLETED', 'REFUNDED') AND confirmed_at IS NOT NULL) OR "
            "(status IN ('PENDING', 'FAILED') AND confirmed_at IS NULL)",
            name="payment_confirmation_state",
        ),
        CheckConstraint(
            "(refunded_amount = 0 AND refunded_at IS NULL AND refunded_by IS NULL AND refund_reason IS NULL AND provider_refund_id IS NULL) OR "
            "(refunded_amount > 0 AND refunded_at IS NOT NULL AND refund_reason IS NOT NULL AND btrim(refund_reason) <> '')",
            name="payment_refund_metadata",
        ),
        CheckConstraint(
            "(source = 'MANUAL' AND provider IS NULL AND provider_account_id IS NULL AND provider_payment_id IS NULL "
            "AND provider_checkout_session_id IS NULL AND provider_refund_id IS NULL) OR "
            "(source = 'PROVIDER' AND provider IS NOT NULL AND provider_account_id IS NOT NULL)",
            name="payment_source_provider_state",
        ),
        CheckConstraint(
            "(failure_code IS NULL AND failure_message IS NULL) OR status = 'FAILED'",
            name="payment_failure_state",
        ),
    )

    invoice_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("invoices.id", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    payment_method: Mapped[PaymentMethod] = mapped_column(
        Enum(PaymentMethod, native_enum=False, length=20), nullable=False,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus, native_enum=False, length=15),
        default=PaymentStatus.PENDING, nullable=False,
    )
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    source: Mapped[PaymentSource] = mapped_column(
        Enum(PaymentSource, native_enum=False, length=20),
        default=PaymentSource.MANUAL,
        nullable=False,
    )
    provider: Mapped[PaymentProviderKind | None] = mapped_column(
        Enum(PaymentProviderKind, native_enum=False, length=20),
        nullable=True,
    )
    provider_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payment_provider_accounts.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    provider_payment_id: Mapped[str | None] = mapped_column(String(255))
    provider_checkout_session_id: Mapped[str | None] = mapped_column(String(255))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    failure_code: Mapped[str | None] = mapped_column(String(100))
    failure_message: Mapped[str | None] = mapped_column(String(500))
    refunded_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=0, nullable=False,
    )
    provider_refund_id: Mapped[str | None] = mapped_column(String(255))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
    )
    refunded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True,
    )
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refund_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)

    invoice: Mapped["Invoice"] = relationship(
        back_populates="payments", foreign_keys=[invoice_id]
    )
    provider_account: Mapped["PaymentProviderAccount | None"] = relationship(
        foreign_keys=[provider_account_id],
    )
