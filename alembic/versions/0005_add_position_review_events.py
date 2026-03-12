"""Add position review events table

Revision ID: 0005
Revises: 0004
Create Date: 2026-03-11 00:10:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "position_review_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("trade_id", sa.Integer(), nullable=False),
        sa.Column("position_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("side", sa.String(length=10), nullable=False),
        sa.Column("management_style", sa.String(length=20), nullable=False),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("reasoning", sa.Text(), nullable=True),
        sa.Column("suggested_stop_loss", sa.Float(), nullable=True),
        sa.Column("reduce_fraction", sa.Float(), nullable=True),
        sa.Column("move_r", sa.Float(), nullable=True),
        sa.Column("held_minutes", sa.Integer(), nullable=True),
        sa.Column("applied", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("applied_action", sa.String(length=20), nullable=True),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["position_id"], ["positions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["trade_id"], ["trades.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_position_review_events_trade_created",
        "position_review_events",
        ["trade_id", "created_at"],
    )
    op.create_index(
        "ix_position_review_events_symbol_created",
        "position_review_events",
        ["symbol", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_position_review_events_symbol_created", table_name="position_review_events")
    op.drop_index("ix_position_review_events_trade_created", table_name="position_review_events")
    op.drop_table("position_review_events")
