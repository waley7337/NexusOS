"""Create the four created_at indexes that TimestampMixin declares but no
migration ever created (model/migration drift, remediation item DB-2).

Every other table got ix_<table>_created_at from its creating migration; these
four tables were created by d1e2f3a4b5c6 and e2f3a4b5c6d7, which spelled out
created_at without the index. Production was built from migrations only, so it
lacks them too.

Built CONCURRENTLY outside the migration transaction, so Stripe webhook and
idempotency writes are not blocked while the index builds. If a concurrent
build fails it leaves an INVALID index: drop it and rerun the upgrade.

Revision ID: d7e8f9a0b1c2
Revises: c6d7e8f9a0b1
Create Date: 2026-12-13
"""
from collections.abc import Sequence

from alembic import op

revision: str = "d7e8f9a0b1c2"
down_revision: str | None = "c6d7e8f9a0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "idempotency_records",
    "payment_provider_accounts",
    "platform_billing_profiles",
    "provider_webhook_events",
)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for table in TABLES:
            op.create_index(
                f"ix_{table}_created_at",
                table,
                ["created_at"],
                unique=False,
                postgresql_concurrently=True,
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for table in reversed(TABLES):
            op.drop_index(
                f"ix_{table}_created_at",
                table_name=table,
                postgresql_concurrently=True,
            )
