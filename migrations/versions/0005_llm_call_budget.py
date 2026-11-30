"""Persist the provider call budget for each chat request."""

from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_turns", sa.Column(
        "llm_calls", sa.Integer(),
        sa.CheckConstraint("llm_calls BETWEEN 0 AND 2", name="chat_llm_budget"),
        nullable=False, server_default=sa.text("0"),
    ))


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM chat_turns WHERE llm_calls > 0 LIMIT 1")).first():
        raise RuntimeError("Cannot discard call-budget records for existing hosted turns")
    op.drop_column("chat_turns", "llm_calls")
