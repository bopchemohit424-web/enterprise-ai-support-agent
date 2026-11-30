from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chat_models import ChatCancellationBinding
from app.models import Order, Payment, Shipment, ShipmentEvent
from app.phase2_models import Cancellation, PaymentAdjustment
from app.services.orders import find
from app.services.unit_of_work import BusinessError, audit

CONFIRMATION_SECONDS = 10 * 60


@dataclass(frozen=True)
class Effect:
    payment_id: int | None
    kind: str
    amount_minor: int
    currency: str


def cancellation_effect(db: Session, order: Order) -> Effect:
    if order.status not in ("placed", "processing"):
        raise BusinessError(409, "order_not_cancellable")
    shipped = db.scalar(select(Shipment.id).where(
        Shipment.order_id == order.id, Shipment.status.in_(("in_transit", "delivered")),
    ).limit(1))
    shipping_event = db.scalar(select(ShipmentEvent.id).join(Shipment).where(
        Shipment.order_id == order.id, ShipmentEvent.status.in_(("in_transit", "delivered")),
    ).limit(1))
    if shipped is not None or shipping_event is not None:
        raise BusinessError(409, "fulfillment_conflict")

    payments = db.scalars(select(Payment).where(Payment.order_id == order.id)).all()
    adjustments = db.scalar(select(PaymentAdjustment.id).where(
        PaymentAdjustment.payment_id.in_([payment.id for payment in payments]),
    ).limit(1))
    active = [payment for payment in payments if payment.status in ("pending", "captured")]
    if len(active) > 1 or adjustments is not None:
        raise BusinessError(409, "payment_conflict")
    if not active:
        return Effect(None, "none", 0, order.currency)

    payment = active[0]
    if payment.currency != order.currency or payment.amount_minor != order.total_minor:
        raise BusinessError(409, "payment_conflict")
    kind = "refund" if payment.status == "captured" else "void"
    return Effect(payment.id, kind, payment.amount_minor, payment.currency)


def preview(
    db: Session, *, customer: int, order_ref: str, request_id: str, now: int,
) -> Cancellation:
    order = find(db, customer, order_ref)
    if order is None:
        raise BusinessError(404, "order_not_found")
    existing = db.scalar(select(Cancellation).where(
        Cancellation.order_id == order.id, Cancellation.customer_id == customer,
        Cancellation.request_id == request_id,
    ))
    if existing is not None:
        return existing

    effect = cancellation_effect(db, order)
    action = Cancellation(
        id=str(uuid4()), order_id=order.id, customer_id=customer, request_id=request_id,
        expected_status=order.status, payment_id=effect.payment_id, effect=effect.kind,
        amount_minor=effect.amount_minor, currency=effect.currency,
        expires_at=now + CONFIRMATION_SECONDS,
    )
    db.add(action)
    audit(db, customer, "cancellation_previewed", action.id, effect.kind, now)
    return action


def confirm(
    db: Session, *, customer: int, order_ref: str, action_id: str, now: int,
    conversation_id: str | None = None,
) -> Cancellation:
    order = find(db, customer, order_ref)
    if order is None:
        raise BusinessError(404, "order_not_found")
    action = db.scalar(select(Cancellation).where(
        Cancellation.id == action_id, Cancellation.order_id == order.id,
        Cancellation.customer_id == customer,
    ))
    if action is None:
        raise BusinessError(404, "cancellation_not_found")
    binding = db.get(ChatCancellationBinding, action.id)
    bound_conversation = binding.conversation_id if binding is not None else None
    if conversation_id != bound_conversation:
        raise BusinessError(404, "cancellation_not_found")
    if action.applied_at is not None:
        return action
    if now >= action.expires_at:
        raise BusinessError(409, "confirmation_expired")
    if order.status != action.expected_status:
        raise BusinessError(409, "order_changed")

    actual = cancellation_effect(db, order)
    expected = Effect(action.payment_id, action.effect, action.amount_minor, action.currency)
    if actual != expected:
        raise BusinessError(409, "payment_effect_changed")

    order.status = "cancelled"
    order.cancelled_at = now
    action.applied_at = now
    if actual.payment_id is not None:
        db.add(PaymentAdjustment(
            payment_id=actual.payment_id, cancellation_id=action.id,
            kind=actual.kind, amount_minor=actual.amount_minor, created_at=now,
        ))
    audit(db, customer, "cancellation_applied", action.id, actual.kind, now)
    return action


def preview_for_chat(
    db: Session, *, customer: int, conversation_id: str, order_ref: str, now: int,
) -> Cancellation:
    # The chat turn and its preview commit together. Use an internal request ID
    # so a separately created Phase 2 preview cannot be claimed by a chat turn.
    action = preview(db, customer=customer, order_ref=order_ref, request_id=str(uuid4()), now=now)
    db.flush()
    db.add(ChatCancellationBinding(cancellation_id=action.id, conversation_id=conversation_id))
    return action
