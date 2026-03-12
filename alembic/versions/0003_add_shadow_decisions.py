"""Add shadow_decisions table

Revision ID: 0003
Revises: 0002
Create Date: 2026-03-10 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "shadow_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("snapshot_id", sa.Integer(), nullable=False),
        sa.Column("signal_id", sa.Integer(), nullable=False),
        sa.Column("symbol", sa.String(length=20), nullable=False),
        sa.Column("profile_name", sa.String(length=50), nullable=False),
        sa.Column("mode", sa.String(length=20), nullable=False),
        sa.Column("direction", sa.String(length=10), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("setup_score", sa.Float(), nullable=True),
        sa.Column("min_confidence", sa.Float(), nullable=False),
        sa.Column("min_setup_score", sa.Float(), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("reject_reason", sa.String(length=500), nullable=True),
        sa.Column("trade_profile", sa.String(length=50), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["signal_id"], ["llm_signals.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["snapshot_id"], ["market_snapshots.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_shadow_decisions_profile_created", "shadow_decisions", ["profile_name", "created_at"])
    op.create_index("ix_shadow_decisions_symbol_created", "shadow_decisions", ["symbol", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_shadow_decisions_symbol_created", table_name="shadow_decisions")
    op.drop_index("ix_shadow_decisions_profile_created", table_name="shadow_decisions")
    op.drop_table("shadow_decisions")
