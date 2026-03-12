"""Add trade partial-exit fields

Revision ID: 0004
Revises: 0003
Create Date: 2026-03-11 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("trades", sa.Column("remaining_qty", sa.Float(), nullable=True))
    op.add_column("trades", sa.Column("realized_pnl_usd", sa.Float(), nullable=False, server_default="0"))
    op.add_column("trades", sa.Column("partial_exit_count", sa.Integer(), nullable=False, server_default="0"))

    op.execute("UPDATE trades SET remaining_qty = qty WHERE remaining_qty IS NULL")
    op.alter_column("trades", "remaining_qty", nullable=False)

    op.alter_column("trades", "realized_pnl_usd", server_default=None)
    op.alter_column("trades", "partial_exit_count", server_default=None)


def downgrade() -> None:
    op.drop_column("trades", "partial_exit_count")
    op.drop_column("trades", "realized_pnl_usd")
    op.drop_column("trades", "remaining_qty")
