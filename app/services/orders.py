from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import PaymentStatusView, PaymentView, ShipmentEventView, ShipmentView, TrackingView
from app.models import Order, Payment, Shipment, ShipmentEvent
from app.phase2_models import PaymentAdjustment


def find(db: Session, customer_id: int, order_ref: str) -> Order | None:
    return db.scalar(
        select(Order).where(Order.customer_id == customer_id, Order.public_ref == order_ref)
    )


def tracking(db: Session, order: Order) -> TrackingView:
    shipments = db.scalars(
        select(Shipment).where(Shipment.order_id == order.id).order_by(Shipment.id)
    ).all()
    events_by_shipment = {shipment.id: [] for shipment in shipments}
    events = db.scalars(
        select(ShipmentEvent)
        .where(ShipmentEvent.shipment_id.in_(events_by_shipment))
        .order_by(ShipmentEvent.occurred_at, ShipmentEvent.id)
    )
    for event in events:
        events_by_shipment[event.shipment_id].append(
            ShipmentEventView(status=event.status, occurred_at=event.occurred_at)
        )
    return TrackingView(
        order_ref=order.public_ref,
        status=order.status,
        last_recorded_at=max([
            order.cancelled_at or order.placed_at,
            *(shipment.updated_at for shipment in shipments),
        ]),
        shipments=[
            ShipmentView(
                tracking_ref=shipment.tracking_ref, status=shipment.status,
                updated_at=shipment.updated_at, events=events_by_shipment[shipment.id],
            )
            for shipment in shipments
        ],
    )


def payment_status(db: Session, order: Order) -> PaymentStatusView:
    latest = db.scalar(
        select(Payment).where(Payment.order_id == order.id)
        .order_by(Payment.recorded_at.desc(), Payment.id.desc()).limit(1)
    )
    if latest is None:
        return PaymentStatusView(order_ref=order.public_ref, status="unrecorded", latest_payment=None)
    cancellation_effect = db.scalar(
        select(PaymentAdjustment.kind)
        .join(Payment)
        .where(Payment.order_id == order.id, PaymentAdjustment.cancellation_id.is_not(None))
    )
    effective_status = {"void": "voided", "refund": "refunded"}.get(
        cancellation_effect, latest.status
    )
    return PaymentStatusView(
        order_ref=order.public_ref, status=effective_status,
        latest_payment=PaymentView(
            status=latest.status, amount_minor=latest.amount_minor,
            currency=latest.currency, recorded_at=latest.recorded_at,
        ),
    )
