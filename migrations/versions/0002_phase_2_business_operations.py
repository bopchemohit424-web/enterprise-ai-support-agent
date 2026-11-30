"""Phase 2 business operations"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        'audit_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('actor_id', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(length=40), nullable=False),
        sa.Column('resource_ref', sa.String(length=64), nullable=False),
        sa.Column('outcome', sa.String(length=48), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['actor_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('audit_events', schema=None) as batch_op:
        batch_op.create_index('ix_audit_resource', ['resource_ref', 'id'], unique=False)

    op.create_table(
        'support_tickets',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('conversation_id', sa.String(length=36), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=True),
        sa.Column('case_key', sa.String(length=100), nullable=False),
        sa.Column('reason', sa.String(length=48), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('assigned_staff_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.Column('resolved_at', sa.Integer(), nullable=True),
        sa.CheckConstraint("(status = 'open' AND assigned_staff_id IS NULL AND resolved_at IS NULL) OR (status = 'assigned' AND assigned_staff_id IS NOT NULL AND resolved_at IS NULL) OR (status = 'resolved' AND assigned_staff_id IS NOT NULL AND resolved_at IS NOT NULL)", name='ticket_lifecycle'),
        sa.ForeignKeyConstraint(['assigned_staff_id'], ['users.id']),
        sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id']),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('conversation_id', 'case_key', name='uq_ticket_case'),
    )
    with op.batch_alter_table('support_tickets', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_support_tickets_assigned_staff_id'), ['assigned_staff_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_support_tickets_customer_id'), ['customer_id'], unique=False)
        batch_op.create_index('ix_ticket_queue', ['status', 'created_at'], unique=False)

    op.create_table(
        'cancellations',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('order_id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('request_id', sa.String(length=36), nullable=False),
        sa.Column('expected_status', sa.String(length=24), nullable=False),
        sa.Column('payment_id', sa.Integer(), nullable=True),
        sa.Column('effect', sa.String(length=16), nullable=False),
        sa.Column('amount_minor', sa.Integer(), nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('expires_at', sa.Integer(), nullable=False),
        sa.Column('applied_at', sa.Integer(), nullable=True),
        sa.CheckConstraint("effect IN ('none', 'void', 'refund')", name='cancel_effect'),
        sa.CheckConstraint('amount_minor >= 0', name='cancel_amount'),
        sa.ForeignKeyConstraint(['customer_id'], ['users.id']),
        sa.ForeignKeyConstraint(['order_id'], ['orders.id']),
        sa.ForeignKeyConstraint(['payment_id'], ['payments.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id', 'request_id', name='uq_cancel_request'),
    )
    with op.batch_alter_table('cancellations', schema=None) as batch_op:
        batch_op.create_index('uq_one_applied_cancellation', ['order_id'], unique=True, sqlite_where=sa.text('applied_at IS NOT NULL'))

    op.create_table(
        'payment_adjustments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('payment_id', sa.Integer(), nullable=False),
        sa.Column('cancellation_id', sa.String(length=36), nullable=True),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('amount_minor', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.Integer(), nullable=False),
        sa.CheckConstraint("(kind = 'item_refund' AND cancellation_id IS NULL) OR (kind IN ('refund', 'void') AND cancellation_id IS NOT NULL)", name='adjustment_source'),
        sa.CheckConstraint("kind IN ('item_refund', 'refund', 'void')", name='adjustment_kind'),
        sa.CheckConstraint('amount_minor >= 0', name='adjustment_amount'),
        sa.ForeignKeyConstraint(['cancellation_id'], ['cancellations.id']),
        sa.ForeignKeyConstraint(['payment_id'], ['payments.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('cancellation_id'),
    )
    with op.batch_alter_table('payment_adjustments', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_payment_adjustments_payment_id'), ['payment_id'], unique=False)

    op.create_table(
        'return_records',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('order_item_id', sa.Integer(), nullable=False),
        sa.Column('adjustment_id', sa.Integer(), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.CheckConstraint('quantity > 0', name='returned_quantity'),
        sa.ForeignKeyConstraint(['adjustment_id'], ['payment_adjustments.id']),
        sa.ForeignKeyConstraint(['order_item_id'], ['order_items.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('adjustment_id'),
    )
    with op.batch_alter_table('return_records', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_return_records_order_item_id'), ['order_item_id'], unique=False)

    with op.batch_alter_table('order_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('return_excluded', sa.Boolean(), server_default=sa.text('0'), nullable=False))

    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.add_column(sa.Column('cancelled_at', sa.Integer(), nullable=True))
        batch_op.drop_constraint("order_status", type_="check")
        batch_op.create_check_constraint(
            "order_status", "status IN ('placed', 'processing', 'shipped', 'delivered', 'cancelled')",
        )
        batch_op.create_check_constraint(
            "order_cancelled_timestamp", "(status = 'cancelled') = (cancelled_at IS NOT NULL)",
        )

def downgrade():
    if any(
        op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first()
        for table in ("audit_events", "support_tickets", "cancellations", "payment_adjustments", "return_records")
    ):
        raise RuntimeError("Cannot downgrade a database with Phase 2 business records")
    with op.batch_alter_table('orders', schema=None) as batch_op:
        batch_op.drop_constraint("order_cancelled_timestamp", type_="check")
        batch_op.drop_constraint("order_status", type_="check")
        batch_op.drop_column('cancelled_at')
        batch_op.create_check_constraint(
            "order_status", "status IN ('placed', 'processing', 'shipped', 'delivered')",
        )

    with op.batch_alter_table('order_items', schema=None) as batch_op:
        batch_op.drop_column('return_excluded')

    with op.batch_alter_table('return_records', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_return_records_order_item_id'))

    op.drop_table('return_records')
    with op.batch_alter_table('payment_adjustments', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_payment_adjustments_payment_id'))

    op.drop_table('payment_adjustments')
    with op.batch_alter_table('cancellations', schema=None) as batch_op:
        batch_op.drop_index('uq_one_applied_cancellation', sqlite_where=sa.text('applied_at IS NOT NULL'))

    op.drop_table('cancellations')
    with op.batch_alter_table('support_tickets', schema=None) as batch_op:
        batch_op.drop_index('ix_ticket_queue')
        batch_op.drop_index(batch_op.f('ix_support_tickets_customer_id'))
        batch_op.drop_index(batch_op.f('ix_support_tickets_assigned_staff_id'))

    op.drop_table('support_tickets')
    with op.batch_alter_table('audit_events', schema=None) as batch_op:
        batch_op.drop_index('ix_audit_resource')

    op.drop_table('audit_events')
