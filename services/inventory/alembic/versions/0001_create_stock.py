"""Create stock table."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001_stock"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("stock"):
        op.create_table(
            "stock",
            sa.Column("sku", sa.String(length=128), nullable=False),
            sa.Column("quantity", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("sku"),
        )


def downgrade() -> None:
    op.drop_table("stock")
