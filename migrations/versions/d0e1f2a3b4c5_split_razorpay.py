"""split-bill shares paid through Razorpay: order/payment ids on shares, gateway_done on the ledger

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d0e1f2a3b4c5"
down_revision: str | Sequence[str] | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("split_shares", sa.Column("provider", sa.String(length=20), server_default="simulated", nullable=False))
    op.add_column("split_shares", sa.Column("gateway_order_id", sa.String(length=60), nullable=True))
    op.add_column("split_shares", sa.Column("gateway_payment_id", sa.String(length=60), nullable=True))
    op.create_unique_constraint("uq_split_shares_gateway_order_id", "split_shares", ["gateway_order_id"])
    op.add_column("ledger_entries", sa.Column("gateway_done", sa.Boolean(), server_default="true", nullable=False))
    # the sweeper looks for the few entries still waiting on a real money movement
    op.create_index(
        "ix_ledger_gateway_pending", "ledger_entries", ["id"], postgresql_where=sa.text("gateway_done = false")
    )


def downgrade() -> None:
    op.drop_index("ix_ledger_gateway_pending", table_name="ledger_entries")
    op.drop_column("ledger_entries", "gateway_done")
    op.drop_constraint("uq_split_shares_gateway_order_id", "split_shares", type_="unique")
    op.drop_column("split_shares", "gateway_payment_id")
    op.drop_column("split_shares", "gateway_order_id")
    op.drop_column("split_shares", "provider")
