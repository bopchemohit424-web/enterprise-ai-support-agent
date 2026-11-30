from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.domain.returns import Decision, allocated_amount, check_window, evaluate
from app.models import Order, OrderItem, Payment, Shipment, ShipmentEvent
from app.phase2_models import PaymentAdjustment, ReturnRecord
from app.services import support
from app.services.unit_of_work import audit


def assess(db: Session, order: Order, item: OrderItem, requested: int, now: int) -> Decision:
    shipments = db.scalars(select(Shipment).where(Shipment.order_id == order.id)).all()
    if order.status != "delivered":
        delivered_event = db.scalar(
            select(ShipmentEvent.id).join(Shipment).where(
                Shipment.order_id == order.id, ShipmentEvent.status == "delivered",
            ).limit(1)
        )
        if delivered_event is not None or any(shipment.status == "delivered" for shipment in shipments):
            return Decision("needs_review", "delivery_status_conflict")
        return Decision("ineligible", "order_not_delivered")
    if len(shipments) != 1 or shipments[0].status != "delivered":
        return Decision("needs_review", "delivery_data_missing_or_ambiguous")

    shipment = shipments[0]
    events = db.scalars(select(ShipmentEvent).where(
        ShipmentEvent.shipment_id == shipment.id,
    ).order_by(ShipmentEvent.occurred_at, ShipmentEvent.id)).all()
    delivery_events = [event for event in events if event.status == "delivered"]
    if (len(delivery_events) != 1 or events[-1].status != "delivered"
            or delivery_events[0].occurred_at < order.placed_at
            or delivery_events[0].occurred_at > shipment.updated_at):
        return Decision("needs_review", "delivery_timestamp_conflict")

    window_decision = check_window(now, delivery_events[0].occurred_at)
    if window_decision is not None:
        return window_decision

    if item.return_excluded:
        return Decision("ineligible", "product_excluded")

    payments = db.scalars(select(Payment).where(Payment.order_id == order.id)).all()
    items = {
        row.id: row for row in db.scalars(select(OrderItem).where(OrderItem.order_id == order.id))
    }
    adjustments = db.execute(
        select(PaymentAdjustment, ReturnRecord)
        .outerjoin(ReturnRecord, ReturnRecord.adjustment_id == PaymentAdjustment.id)
        .where(or_(
            PaymentAdjustment.payment_id.in_([row.id for row in payments]),
            ReturnRecord.order_item_id.in_(items),
        ))
    ).all()
    captures = [payment for payment in payments if payment.status == "captured"]
    if not captures and adjustments:
        return Decision("needs_review", "refund_history_conflict")
    if not payments:
        return Decision("needs_review", "payment_missing")
    if not captures:
        return Decision("ineligible", "payment_not_captured")
    if len(captures) != 1 or any(payment.status == "pending" for payment in payments):
        return Decision("needs_review", "payment_status_conflict")
    payment = captures[0]
    if payment.currency != order.currency or payment.amount_minor != order.total_minor:
        return Decision("needs_review", "payment_amount_or_currency_conflict")

    if sum(row.paid_minor for row in items.values()) > payment.amount_minor:
        return Decision("needs_review", "item_amount_conflict")

    units: dict[int, int] = defaultdict(int)
    refunded: dict[int, int] = defaultdict(int)
    for adjustment, record in adjustments:
        if (adjustment.payment_id != payment.id or adjustment.kind != "item_refund"
                or record is None or record.order_item_id not in items):
            return Decision("needs_review", "refund_history_conflict")
        units[record.order_item_id] += record.quantity
        refunded[record.order_item_id] += adjustment.amount_minor

    for item_id, quantity in units.items():
        recorded_item = items[item_id]
        if (quantity > recorded_item.quantity
                or refunded[item_id] != allocated_amount(
                    recorded_item.paid_minor, recorded_item.quantity, quantity
                )):
            return Decision("needs_review", "refund_history_conflict")

    return evaluate(
        requested=requested, purchased=item.quantity, item_paid=item.paid_minor, previous_units=units[item.id],
        captured=payment.amount_minor, refunded=sum(refunded.values()),
    )


def assess_for_conversation(
    db: Session, order: Order, item: OrderItem, requested: int,
    *, customer: int, conversation_id: str, now: int,
) -> tuple[Decision, str | None]:
    """Record the decision and existing review workflow inside the caller's transaction."""
    decision = assess(db, order, item, requested, now)
    audit(db, customer, "eligibility_checked", f"{order.public_ref}:{item.id}", decision.reason, now)
    if decision.status != "needs_review":
        return decision, None
    ticket = support.open_ticket(
        db, customer=customer, conversation_id=conversation_id, order_id=order.id,
        case_key=f"eligibility:{item.id}:{decision.reason}", reason=decision.reason, now=now,
    )
    return decision, ticket.id
