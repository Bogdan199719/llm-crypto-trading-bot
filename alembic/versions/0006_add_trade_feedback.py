"""Add trade feedback table

Revision ID: 0006
Revises: 0005
Create Date: 2026-03-12 06:40:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "trade_feedback",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("side", sa.String(length=10), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("outcome_label", sa.String(length=50), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["trade_id"], ["trades.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("trade_id", name="uq_trade_feedback_trade_id"),
    )
    op.create_index(
        "ix_trade_feedback_symbol_created",
        "trade_feedback",
        ["symbol", "created_at"],
    )
    op.create_index(
        "ix_trade_feedback_label_created",
        "trade_feedback",
        ["outcome_label", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_trade_feedback_label_created", table_name="trade_feedback")
    op.drop_index("ix_trade_feedback_symbol_created", table_name="trade_feedback")
    op.drop_table("trade_feedback")
