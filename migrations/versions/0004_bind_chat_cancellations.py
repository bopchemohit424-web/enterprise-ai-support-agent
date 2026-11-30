"""Bind chat cancellation previews to their originating conversation."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_cancellation_bindings",
        sa.Column("cancellation_id", sa.String(36), sa.ForeignKey("cancellations.id"), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id"), nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM chat_cancellation_bindings LIMIT 1")).first():
        raise RuntimeError("Cannot downgrade while chat cancellation bindings exist")
    op.drop_table("chat_cancellation_bindings")
