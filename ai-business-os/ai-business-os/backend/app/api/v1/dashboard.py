"""Dashboard metrics endpoint — tenant-scoped operational KPIs.

Returns live aggregations across Finance, CRM, Projects, HR, and Inventory.
Any active user may call it (it is the home screen), but each section, and
in CRM and Projects each figure, is included only when the caller holds a
permission that already grants the same data elsewhere (see
`SECTION_PERMISSIONS`). A section the caller may not see is omitted and its
query is never run; it is not returned as zero, which would look like data.

All queries are:
  * Tenant-scoped via company_id parameter (never trusting caller-supplied IDs
    from the JSON body; company_id always comes from the verified session user).
  * Parameterized — no string interpolation in SQL.
  * Using indexed columns only (verified against existing schema indexes).

Index usage per query:
  invoices    → ix_invoices_company_status    (company_id, status)
  payments    → ix_payments_company_payment_date_id  (company_id, payment_date, id)
  customers   → ix_customers_company_id
  leads       → ix_leads_company_id
  deals       → ix_deals_company_id
  projects    → ix_projects_company_status    (company_id, status)
  tasks       → ix_tasks_company_status + ix_tasks_company_due
  employees   → ix_employees_company_id
  inventory   → ix_inventory_company_id + uq_inventory_warehouse_product
"""
from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.core.permissions import FINANCE_AGGREGATE_PERMISSIONS
from app.db.session import get_db
from app.dependencies.auth import CurrentUser, get_current_active_user
from app.schemas.response import ApiResponse

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
ActiveUser = Annotated[CurrentUser, Depends(get_current_active_user)]

# Any one of the listed permissions unlocks the figure. Each list mirrors the
# read endpoint that already exposes the same data: `reports.view` grants the
# CRM and inventory aggregates because GET /reports/summary returns them to
# that permission. Finance uses the shared set, which excludes `reports.view`
# (SEC-4): money needs a finance permission everywhere.
SECTION_PERMISSIONS: dict[str, frozenset[str]] = {
    "finance": FINANCE_AGGREGATE_PERMISSIONS,
    "crm.customers": frozenset({"customers.read", "reports.view"}),
    "crm.leads": frozenset({"leads.read", "reports.view"}),
    "crm.deals": frozenset({"deals.read", "reports.view"}),
    "projects.projects": frozenset({"projects.read"}),
    "projects.tasks": frozenset({"tasks.read"}),
    "hr": frozenset({"employees.read"}),
    "inventory": frozenset({"inventory.read", "reports.view"}),
}


def _allowed(user: CurrentUser, key: str) -> bool:
    return bool(user.permissions & SECTION_PERMISSIONS[key])


@router.get("/metrics")
async def get_dashboard_metrics(
    db: DbSession,
    user: ActiveUser,
) -> ApiResponse[dict]:
    """Return live tenant-scoped operational metrics for the dashboard.

    All counts exclude soft-deleted rows (deleted_at IS NULL).
    Monetary values are returned as strings to preserve Decimal precision.
    """
    cid = str(user.company_id)

    today = date.today()
    month_start = today.replace(day=1)

    data: dict = {"asOf": today.isoformat(), "monthStart": month_start.isoformat()}

    if _allowed(user, "finance"):
        data["finance"] = await _finance(db, cid, today, month_start)
    crm = await _crm(db, cid, user)
    if crm:
        data["crm"] = crm
    projects = await _projects(db, cid, today, user)
    if projects:
        data["projects"] = projects
    if _allowed(user, "hr"):
        data["hr"] = {
            "employeeCount": await _count(
                db,
                # Active employees only (excludes on-leave and terminated).
                "SELECT COUNT(*) FROM employees WHERE company_id = :cid"
                " AND deleted_at IS NULL AND status = 'ACTIVE'",
                {"cid": cid},
            )
        }
    if _allowed(user, "inventory"):
        data["inventory"] = {
            "lowStockCount": await _count(
                db,
                "SELECT COUNT(*) FROM inventory WHERE company_id = :cid"
                " AND deleted_at IS NULL AND quantity <= minimum_quantity",
                {"cid": cid},
            )
        }

    return ApiResponse.ok(data=data)


async def _count(db: AsyncSession, sql: str, params: dict) -> int:
    return int((await db.execute(text(sql), params)).scalar_one())


async def _finance(db: AsyncSession, cid: str, today: date, month_start: date) -> dict:
    """Open/overdue invoices and revenue collected this month.

    Uses ix_invoices_company_status and ix_payments_company_payment_date_id.
    """
    finance_row = (
        await db.execute(
            text(
                """
                SELECT
                  COUNT(*) FILTER (
                    WHERE status IN ('SENT', 'PARTIALLY_PAID', 'OVERDUE')
                  ) AS open_invoice_count,
                  COUNT(*) FILTER (WHERE status = 'OVERDUE') AS overdue_invoice_count,
                  COALESCE(SUM(total) FILTER (
                    WHERE status IN ('SENT', 'PARTIALLY_PAID', 'OVERDUE')
                  ), 0) AS outstanding_amount
                FROM invoices
                WHERE company_id = :cid
                  AND deleted_at IS NULL
                """
            ),
            {"cid": cid},
        )
    ).fetchone()
    payment_row = (
        await db.execute(
            text(
                """
                SELECT
                  COUNT(*) AS payment_count,
                  COALESCE(SUM(amount - refunded_amount), 0) AS collected_amount
                FROM payments
                WHERE company_id = :cid
                  AND deleted_at IS NULL
                  AND status = 'COMPLETED'
                  AND payment_date >= :month_start
                  AND payment_date <= :today
                """
            ),
            {"cid": cid, "month_start": month_start, "today": today},
        )
    ).fetchone()
    return {
        "openInvoiceCount": int(finance_row.open_invoice_count) if finance_row else 0,
        "overdueInvoiceCount": int(finance_row.overdue_invoice_count) if finance_row else 0,
        "outstandingAmount": str(finance_row.outstanding_amount) if finance_row else "0",
        "collectedThisMonth": str(payment_row.collected_amount) if payment_row else "0",
        "collectedPaymentCount": int(payment_row.payment_count) if payment_row else 0,
    }


async def _crm(db: AsyncSession, cid: str, user: CurrentUser) -> dict:
    """Customer, open lead and open deal counts; only permitted figures are queried."""
    crm: dict = {}
    if _allowed(user, "crm.customers"):
        crm["customerCount"] = await _count(
            db,
            "SELECT COUNT(*) FROM customers WHERE company_id = :cid AND deleted_at IS NULL",
            {"cid": cid},
        )
    if _allowed(user, "crm.leads"):
        crm["openLeadCount"] = await _count(
            db,
            "SELECT COUNT(*) FROM leads WHERE company_id = :cid AND deleted_at IS NULL"
            " AND pipeline_stage NOT IN ('WON', 'LOST')",
            {"cid": cid},
        )
    if _allowed(user, "crm.deals"):
        crm["openDealCount"] = await _count(
            db,
            "SELECT COUNT(*) FROM deals WHERE company_id = :cid AND deleted_at IS NULL"
            " AND status NOT IN ('WON', 'LOST')",
            {"cid": cid},
        )
    return crm


async def _projects(db: AsyncSession, cid: str, today: date, user: CurrentUser) -> dict:
    """Project and task counts.

    Uses ix_projects_company_status, ix_tasks_company_status, ix_tasks_company_due.
    """
    projects: dict = {}
    if _allowed(user, "projects.projects"):
        row = (
            await db.execute(
                text(
                    """
                    SELECT
                      COUNT(*) FILTER (WHERE status = 'ACTIVE') AS active_project_count,
                      COUNT(*) AS total_project_count
                    FROM projects
                    WHERE company_id = :cid AND deleted_at IS NULL
                    """
                ),
                {"cid": cid},
            )
        ).fetchone()
        projects["activeProjectCount"] = int(row.active_project_count) if row else 0
        projects["totalProjectCount"] = int(row.total_project_count) if row else 0
    if _allowed(user, "projects.tasks"):
        row = (
            await db.execute(
                text(
                    """
                    SELECT
                      COUNT(*) FILTER (
                        WHERE due_date < :today
                          AND status NOT IN ('DONE', 'CANCELED')
                      ) AS overdue_task_count,
                      COUNT(*) FILTER (
                        WHERE status NOT IN ('DONE', 'CANCELED')
                      ) AS open_task_count
                    FROM tasks
                    WHERE company_id = :cid AND deleted_at IS NULL
                    """
                ),
                {"cid": cid, "today": today},
            )
        ).fetchone()
        projects["openTaskCount"] = int(row.open_task_count) if row else 0
        projects["overdueTaskCount"] = int(row.overdue_task_count) if row else 0
    return projects
