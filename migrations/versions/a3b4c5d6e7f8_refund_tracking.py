"""track whether each refund reached the bank (so a stuck one can be seen and retried)

Revision ID: a3b4c5d6e7f8
Revises: f2a3b4c5d6e7
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3b4c5d6e7f8"
down_revision: str | Sequence[str] | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("payment_attempts", sa.Column("refund_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payment_attempts", sa.Column("refund_settled_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("payment_attempts", sa.Column("refund_failures", sa.Integer(), server_default="0", nullable=False))
    op.add_column("payment_attempts", sa.Column("refund_error", sa.String(length=200), nullable=True))
    # Refunds made before this existed: treat them as finished (we cannot know better without asking the bank).
    op.execute(
        "UPDATE payment_attempts SET refund_started_at = updated_at, refund_settled_at = updated_at "
        "WHERE status = 'refunded'"
    )


def downgrade() -> None:
    op.drop_column("payment_attempts", "refund_error")
    op.drop_column("payment_attempts", "refund_failures")
    op.drop_column("payment_attempts", "refund_settled_at")
    op.drop_column("payment_attempts", "refund_started_at")
