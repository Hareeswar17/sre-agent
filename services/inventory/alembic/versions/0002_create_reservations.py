"""Create order inventory reservations and cancellation records."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_reservations"
down_revision: str | None = "0001_stock"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reservations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.String(length=128), nullable=False),
        sa.Column("sku", sa.String(length=128), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "sku", name="uq_reservations_order_sku"),
    )
    op.create_index("ix_reservations_order_id", "reservations", ["order_id"])


def downgrade() -> None:
    op.drop_index("ix_reservations_order_id", table_name="reservations")
    op.drop_table("reservations")
