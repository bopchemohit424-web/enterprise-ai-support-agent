from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Cancellation(Base):
    __tablename__ = "cancellations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    request_id: Mapped[str] = mapped_column(String(36))
    expected_status: Mapped[str] = mapped_column(String(24))
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"))
    effect: Mapped[str] = mapped_column(String(16))
    amount_minor: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    expires_at: Mapped[int]
    applied_at: Mapped[int | None]
    __table_args__ = (
        UniqueConstraint("order_id", "request_id", name="uq_cancel_request"),
        CheckConstraint("effect IN ('none', 'void', 'refund')", name="cancel_effect"),
        CheckConstraint("amount_minor >= 0", name="cancel_amount"),
        Index(
            "uq_one_applied_cancellation", "order_id", unique=True,
            sqlite_where=text("applied_at IS NOT NULL"),
        ),
    )


class PaymentAdjustment(Base):
    __tablename__ = "payment_adjustments"

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"), index=True)
    cancellation_id: Mapped[str | None] = mapped_column(ForeignKey("cancellations.id"), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    amount_minor: Mapped[int]
    created_at: Mapped[int]
    __table_args__ = (
        CheckConstraint("kind IN ('item_refund', 'refund', 'void')", name="adjustment_kind"),
        CheckConstraint("amount_minor >= 0", name="adjustment_amount"),
        CheckConstraint(
            "(kind = 'item_refund' AND cancellation_id IS NULL) OR "
            "(kind IN ('refund', 'void') AND cancellation_id IS NOT NULL)",
            name="adjustment_source",
        ),
    )


class ReturnRecord(Base):
    __tablename__ = "return_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"), index=True)
    adjustment_id: Mapped[int] = mapped_column(ForeignKey("payment_adjustments.id"), unique=True)
    quantity: Mapped[int]
    __table_args__ = (CheckConstraint("quantity > 0", name="returned_quantity"),)


class SupportTicket(Base):
    __tablename__ = "support_tickets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    case_key: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16))
    assigned_staff_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[int]
    resolved_at: Mapped[int | None]
    __table_args__ = (
        UniqueConstraint("conversation_id", "case_key", name="uq_ticket_case"),
        CheckConstraint(
            "(status = 'open' AND assigned_staff_id IS NULL AND resolved_at IS NULL) OR "
            "(status = 'assigned' AND assigned_staff_id IS NOT NULL AND resolved_at IS NULL) OR "
            "(status = 'resolved' AND assigned_staff_id IS NOT NULL AND resolved_at IS NOT NULL)",
            name="ticket_lifecycle",
        ),
        Index("ix_ticket_queue", "status", "created_at"),
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(40))
    resource_ref: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(48))
    created_at: Mapped[int]
    __table_args__ = (Index("ix_audit_resource", "resource_ref", "id"),)
