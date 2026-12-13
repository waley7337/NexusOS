"""Shared permission sets for data that more than one endpoint aggregates.

Finance aggregates (invoice totals, outstanding receivables, payments
collected) appear in `/finance/*`, `/dashboard/metrics`, `/reports/summary`
and the assistant's `reports_summary` tool. They all use this one set so the
rule cannot drift between them: a caller sees money only if it holds a
permission that already lets it read finance data.

`reports.view` is deliberately *not* here. It grants the reports screen and
its CRM and inventory counts, not finance (SEC-4).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.dependencies.auth import CurrentUser

FINANCE_AGGREGATE_PERMISSIONS: frozenset[str] = frozenset({"finance.view", "invoices.read"})


def can_view_finance_aggregates(user: "CurrentUser") -> bool:
    return bool(user.permissions & FINANCE_AGGREGATE_PERMISSIONS)
