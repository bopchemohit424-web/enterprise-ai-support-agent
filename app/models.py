from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="customer")
    active: Mapped[bool] = mapped_column(default=True)
    __table_args__ = (CheckConstraint("role IN ('customer', 'staff')", name="user_role"),)


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[int] = mapped_column(index=True)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    public_ref: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[str] = mapped_column(String(24))
    placed_at: Mapped[int]
    cancelled_at: Mapped[int | None]
    total_minor: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    __table_args__ = (
        CheckConstraint("status IN ('placed', 'processing', 'shipped', 'delivered', 'cancelled')", name="order_status"),
        CheckConstraint(
            "(status = 'cancelled') = (cancelled_at IS NOT NULL)", name="order_cancelled_timestamp",
        ),
        CheckConstraint("total_minor >= 0", name="order_total"),
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int]
    paid_minor: Mapped[int]
    return_excluded: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    __table_args__ = (
        CheckConstraint("quantity > 0", name="item_quantity"),
        CheckConstraint("paid_minor >= 0", name="item_amount"),
    )


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    tracking_ref: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(24))
    updated_at: Mapped[int]
    __table_args__ = (
        CheckConstraint("status IN ('label_created', 'in_transit', 'delivered')", name="shipment_status"),
    )


class ShipmentEvent(Base):
    __tablename__ = "shipment_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipments.id"), index=True)
    status: Mapped[str] = mapped_column(String(24))
    occurred_at: Mapped[int]
    __table_args__ = (
        CheckConstraint("status IN ('label_created', 'in_transit', 'delivered')", name="shipment_event_status"),
    )


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    simulated_ref: Mapped[str] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(16))
    amount_minor: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    recorded_at: Mapped[int]
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'captured', 'failed')", name="payment_status"),
        CheckConstraint("amount_minor >= 0", name="payment_amount"),
    )


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[int]


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
    author: Mapped[str] = mapped_column(String(16), default="customer")
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[int]
    __table_args__ = (
        CheckConstraint("author IN ('customer', 'assistant', 'staff')", name="message_author"),
        Index("ix_messages_conversation_cursor", "conversation_id", "id"),
    )
