"""Create fictional demo records and print credentials for newly created accounts."""

from secrets import token_urlsafe
from time import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.core.settings import database_path
from app.db import make_engine
from app.models import Order, OrderItem, Payment, Shipment, ShipmentEvent, User


def seed(db: Session, *, passwords: dict[str, str] | None = None) -> dict[str, str]:
    credentials = {}
    customers = {}
    for name in ("nova", "river"):
        login = f"{name}@example.test"
        user = db.scalar(select(User).where(User.login == login))
        if user is None:
            password = passwords[login] if passwords is not None else token_urlsafe(18)
            user = User(login=login, password_hash=hash_password(password), role="customer")
            db.add(user)
            db.flush()
            credentials[login] = password
        if user.role != "customer":
            raise ValueError(f"Demo login {login} is already assigned to a non-customer account")
        customers[name] = user.id

    now = int(time())
    fixtures = (
        ("nova", "DEMO-1001", "delivered", "captured", 4299),
        ("nova", "DEMO-1002", "processing", "pending", 1599),
        ("river", "DEMO-2001", "placed", "failed", 2599),
        ("river", "DEMO-2002", "placed", None, 899),
    )
    for name, ref, order_status, payment_status, total in fixtures:
        if db.scalar(select(Order.id).where(Order.public_ref == ref)) is not None:
            continue
        order = Order(
            customer_id=customers[name], public_ref=ref, status=order_status,
            placed_at=now - 86400, total_minor=total, currency="USD",
        )
        db.add(order)
        db.flush()
        db.add(OrderItem(order_id=order.id, sku=f"SKU-{ref}", quantity=1, paid_minor=total))
        if payment_status:
            db.add(Payment(
                order_id=order.id, simulated_ref=f"PAY-{ref}", status=payment_status,
                amount_minor=total, currency="USD", recorded_at=now - 86300,
            ))
        if order_status == "delivered":
            shipment = Shipment(
                order_id=order.id, tracking_ref=f"SHIP-{ref}", status="delivered", updated_at=now
            )
            db.add(shipment)
            db.flush()
            db.add_all([
                ShipmentEvent(shipment_id=shipment.id, status="label_created", occurred_at=now - 72000),
                ShipmentEvent(shipment_id=shipment.id, status="in_transit", occurred_at=now - 36000),
                ShipmentEvent(shipment_id=shipment.id, status="delivered", occurred_at=now),
            ])

    db.commit()
    return credentials


def main() -> None:
    engine = make_engine(database_path())
    try:
        with Session(engine) as db:
            credentials = seed(db)
    finally:
        engine.dispose()
    if not credentials:
        print("Demo accounts already exist. Their passwords were left unchanged.")
    for login, password in credentials.items():
        print(f"{login}  {password}")


if __name__ == "__main__":
    main()
