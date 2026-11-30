"""Store chat turns and structured conversation context."""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chat_memory",
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id"), primary_key=True),
        sa.Column("context_json", sa.Text(), nullable=False),
    )
    op.create_table(
        "chat_turns",
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.id"), primary_key=True),
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id"), nullable=False, unique=True),
        sa.Column("response_json", sa.Text()),
        sa.Column("lease_token", sa.String(36)),
        sa.Column("lease_until", sa.Integer()),
        sa.CheckConstraint("(lease_token IS NULL) = (lease_until IS NULL)", name="chat_lease_pair"),
        sa.CheckConstraint("response_json IS NULL OR lease_token IS NULL", name="chat_completed_unleased"),
    )
    op.create_index(
        "uq_chat_pending_conversation", "chat_turns", ["conversation_id"],
        unique=True, sqlite_where=sa.text("response_json IS NULL"),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM chat_turns LIMIT 1")).first():
        raise RuntimeError("Cannot downgrade a database with saved chat turns")
    op.drop_table("chat_turns")
    op.drop_table("chat_memory")
