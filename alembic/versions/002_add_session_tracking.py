"""Add session tracking to conversations

Revision ID: 002
Revises: 001
Create Date: 2024-01-02 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("session_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("conversations", sa.Column("step_results", sa.dialects.postgresql.JSONB, nullable=True))
    op.execute("UPDATE conversations SET session_id = id WHERE session_id IS NULL")
    op.alter_column("conversations", "session_id", nullable=False)
    op.create_index("ix_conversations_session_id", "conversations", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_conversations_session_id")
    op.drop_column("conversations", "step_results")
    op.drop_column("conversations", "session_id")
