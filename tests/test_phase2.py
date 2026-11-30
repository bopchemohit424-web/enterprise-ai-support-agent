from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import time
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.api import business_routes
from app.core.security import hash_password
from app.core.settings import database_path
from app.db import make_engine
from app.domain.returns import WINDOW_SECONDS
from app.main import app
from app.models import Order, OrderItem, Payment, Shipment, ShipmentEvent, User
from app.phase2_models import AuditEvent, Cancellation, PaymentAdjustment, ReturnRecord, SupportTicket
from test_phase1 import API, NOVA, RIVER, ROOT, client, demo, headers_for, login


DELIVERED = "DEMO-1001"
PROCESSING = "DEMO-1002"


def conversation(client, headers):
    result = client.post(f"{API}/conversations", headers=headers)
    assert result.status_code == 201
    return result.json()["id"]


def item_id(client, headers):
    return client.get(f"{API}/orders/{DELIVERED}/items", headers=headers).json()[0]["id"]


def assess(client, headers, conversation_id, item, quantity=1):
    return client.post(
        f"{API}/orders/{DELIVERED}/items/{item}/eligibility", headers=headers,
        json={"conversation_id": conversation_id, "quantity": quantity},
    )


def order(db, ref):
    return db.scalar(select(Order).where(Order.public_ref == ref))


def preview(client, headers, ref=PROCESSING, request_id=None):
    return client.post(
        f"{API}/orders/{ref}/cancellations", headers=headers,
        json={"request_id": str(request_id or uuid4())},
    )


def confirm(client, headers, action_id, ref=PROCESSING, confirmed=True):
    return client.post(
        f"{API}/orders/{ref}/cancellations/{action_id}/confirm", headers=headers,
        json={"confirmed": confirmed},
    )


def new_ticket(client, headers, conversation_id, order_ref=None, request_id=None):
    return client.post(f"{API}/tickets", headers=headers, json={
        "conversation_id": conversation_id, "request_id": str(request_id or uuid4()),
        "order_ref": order_ref,
    })


def staff_headers(client, demo, name):
    login_id = f"{name}@example.test"
    password = str(uuid4())
    with Session(demo[0]) as db:
        db.add(User(login=login_id, password_hash=hash_password(password), role="staff"))
        db.commit()
    response = login(client, login_id, password)
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.parametrize(
    "offset,status,reason,amount",
    [(0, "eligible", "within_policy", 4299),
     (1, "ineligible", "return_window_closed", None),
     (-WINDOW_SECONDS - 1, "needs_review", "delivery_timestamp_conflict", None)],
)
def test_return_window(client, demo, monkeypatch, offset, status, reason, amount):
    headers = headers_for(client, demo)
    with Session(demo[0]) as db:
        delivered_at = db.scalar(
            select(ShipmentEvent.occurred_at).where(ShipmentEvent.status == "delivered")
        )
    monkeypatch.setattr(business_routes, "time", lambda: delivered_at + WINDOW_SECONDS + offset)
    result = assess(client, headers, conversation(client, headers), item_id(client, headers))
    assert result.status_code == 200
    outcome = result.json()
    assert (outcome["status"], outcome["reason"], outcome["estimated_refund_minor"]) == (status, reason, amount)
    assert outcome["policy_version"] == "returns-v1"
    assert bool(outcome["ticket_id"]) == (status == "needs_review")


@pytest.mark.parametrize("quantity", [0, -1, True, "1"])
def test_return_quantity_validation(client, demo, quantity):
    headers = headers_for(client, demo)
    assert assess(client, headers, conversation(client, headers), item_id(client, headers), quantity).status_code == 422


@pytest.mark.parametrize(
    "scenario,reason",
    [("excluded", "product_excluded"), ("failed", "payment_not_captured"),
     ("pending", "payment_not_captured"), ("placed", "delivery_status_conflict"),
     ("no_event", "delivery_timestamp_conflict"), ("missing_payment", "payment_missing"),
     ("wrong_currency", "payment_amount_or_currency_conflict")],
)
def test_return_rules_and_review_dedup(client, demo, scenario, reason):
    headers = headers_for(client, demo)
    item = item_id(client, headers)
    thread = conversation(client, headers)
    with Session(demo[0]) as db:
        record = order(db, DELIVERED)
        payment = db.scalar(select(Payment).where(Payment.order_id == record.id))
        if scenario == "excluded":
            db.get(OrderItem, item).return_excluded = True
        elif scenario in ("failed", "pending"):
            payment.status = scenario
        elif scenario == "placed":
            record.status = "placed"
        elif scenario == "no_event":
            db.delete(db.scalar(select(ShipmentEvent).where(ShipmentEvent.status == "delivered")))
        elif scenario == "missing_payment":
            db.delete(payment)
        elif scenario == "wrong_currency":
            payment.currency = "EUR"
        db.commit()

    first = assess(client, headers, thread, item).json()
    assert first["reason"] == reason
    assert first["estimated_refund_minor"] is None
    if scenario in ("excluded", "failed", "pending"):
        assert first["status"] == "ineligible"
        assert first["ticket_id"] is None
    else:
        assert first["status"] == "needs_review"
        identifier = first["ticket_id"]
        assert identifier == assess(client, headers, thread, item).json()["ticket_id"]
        assert client.get(f"{API}/tickets/{identifier}", headers=headers).json()["status"] == "open"
        with Session(demo[0]) as db:
            assert db.scalar(select(func.count()).select_from(SupportTicket)) == 1


def test_partial_refunds_respect_quantity_and_rounding(client, demo):
    headers = headers_for(client, demo)
    item = item_id(client, headers)
    thread = conversation(client, headers)
    with Session(demo[0]) as db:
        purchased = db.get(OrderItem, item)
        purchased.quantity = 3
        purchased.paid_minor = 4298
        payment = db.scalar(select(Payment).where(Payment.order_id == order(db, DELIVERED).id))
        adjustment = PaymentAdjustment(
            payment_id=payment.id, kind="item_refund", amount_minor=1432, created_at=int(time()),
        )
        db.add(adjustment)
        db.flush()
        record = ReturnRecord(order_item_id=item, adjustment_id=adjustment.id, quantity=1)
        db.add(record)
        db.commit()

    assert assess(client, headers, thread, item, 2).json()["estimated_refund_minor"] == 2866
    assert assess(client, headers, thread, item, 3).json()["reason"] == "quantity_exceeds_remaining"
    with Session(demo[0]) as db:
        historical = db.scalar(select(PaymentAdjustment))
        historical.amount_minor = 4298
        db.scalar(select(ReturnRecord)).quantity = 3
        db.commit()
    assert assess(client, headers, thread, item).json()["reason"] == "quantity_exceeds_remaining"
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(PaymentAdjustment)) == 1
        db.scalar(select(PaymentAdjustment)).amount_minor = 4300
        db.commit()
    decision = assess(client, headers, thread, item).json()
    assert decision["reason"] == "refund_history_conflict"
    assert decision["ticket_id"]


def test_customer_access_is_scoped(client, demo):
    nova = headers_for(client, demo)
    river = headers_for(client, demo, RIVER)
    item = item_id(client, nova)
    nova_thread = conversation(client, nova)
    assert client.get(f"{API}/orders/{DELIVERED}/items", headers=river).status_code == 404
    assert assess(client, river, conversation(client, river), item).status_code == 404
    assert assess(client, nova, conversation(client, river), item).status_code == 404
    assert assess(client, nova, nova_thread, item + 1).status_code == 404
    assert preview(client, river).status_code == 404
    action_id = preview(client, nova).json()["id"]
    assert confirm(client, river, action_id).status_code == 404
    assert confirm(client, nova, action_id, DELIVERED).status_code == 404
    assert new_ticket(client, river, nova_thread).status_code == 404
    assert new_ticket(client, river, conversation(client, river), DELIVERED).status_code == 404
    assert client.get(f"{API}/staff/tickets", headers=nova).status_code == 403
    assert client.get(f"{API}/staff/tickets").status_code == 401


def test_preview_requires_explicit_confirmation_and_replays(client, demo):
    headers = headers_for(client, demo)
    request_id = uuid4()
    previewed = preview(client, headers, request_id=request_id)
    assert previewed.status_code == 200
    action = previewed.json()
    assert action["order_ref"] == PROCESSING
    assert action == preview(client, headers, request_id=request_id).json()
    assert (action["effect"], action["amount_minor"], action["applied_at"]) == ("void", 1599, None)
    assert confirm(client, headers, action["id"], confirmed=False).status_code == 409
    assert confirm(client, headers, action["id"], confirmed="true").status_code == 422
    assert client.get(f"{API}/orders/{PROCESSING}/tracking", headers=headers).json()["status"] == "processing"

    applied = confirm(client, headers, action["id"])
    assert applied.status_code == 200
    assert applied.json()["applied_at"]
    assert confirm(client, headers, action["id"]).json() == applied.json()
    payment = client.get(f"{API}/orders/{PROCESSING}/payment", headers=headers).json()
    assert payment["status"] == "voided"
    assert payment["latest_payment"]["status"] == "pending"
    assert client.get(f"{API}/orders/{PROCESSING}/tracking", headers=headers).json()["status"] == "cancelled"


@pytest.mark.parametrize("original_status", ["shipped", "delivered"])
def test_rejects_dispatched_order(client, demo, original_status):
    headers = headers_for(client, demo)
    with Session(demo[0]) as db:
        order(db, PROCESSING).status = original_status
        db.commit()
    result = preview(client, headers)
    assert result.status_code == 409
    assert result.json()["detail"] == "order_not_cancellable"


@pytest.mark.parametrize(
    "change,reason",
    [("expiry", "confirmation_expired"), ("order", "order_changed"), ("payment", "payment_effect_changed"),
     ("fulfillment", "fulfillment_conflict")],
)
def test_confirmation_rechecks_snapshot(client, demo, monkeypatch, change, reason):
    headers = headers_for(client, demo)
    now = int(time())
    monkeypatch.setattr(business_routes, "time", lambda: now)
    action = preview(client, headers).json()
    if change == "expiry":
        monkeypatch.setattr(business_routes, "time", lambda: now + 600)
    else:
        with Session(demo[0]) as db:
            record = order(db, PROCESSING)
            if change == "order":
                record.status = "shipped"
            elif change == "payment":
                db.scalar(select(Payment).where(Payment.order_id == record.id)).status = "captured"
            else:
                db.add(Shipment(
                    order_id=record.id, tracking_ref="SHIP-CONFLICT", status="in_transit", updated_at=now,
                ))
            db.commit()
    result = confirm(client, headers, action["id"])
    assert result.status_code == 409
    assert result.json()["detail"] == reason
    with Session(demo[0]) as db:
        assert db.get(Cancellation, action["id"]).applied_at is None
        assert db.scalar(select(func.count()).select_from(PaymentAdjustment)) == 0


@pytest.mark.parametrize(
    "ref,account,effect,amount",
    [(PROCESSING, NOVA, "refund", 1599), ("DEMO-2001", RIVER, "none", 0),
     ("DEMO-2002", RIVER, "none", 0)],
)
def test_capture_refund_and_no_payment_effect(client, demo, ref, account, effect, amount):
    headers = headers_for(client, demo, account)
    if effect == "refund":
        with Session(demo[0]) as db:
            db.scalar(select(Payment).where(Payment.order_id == order(db, ref).id)).status = "captured"
            db.commit()
    action = preview(client, headers, ref).json()
    assert (action["effect"], action["amount_minor"]) == (effect, amount)
    assert confirm(client, headers, action["id"], ref).status_code == 200
    with Session(demo[0]) as db:
        rows = db.scalars(select(PaymentAdjustment)).all()
        assert [(row.kind, row.amount_minor) for row in rows] == (
            [("refund", amount)] if effect == "refund" else []
        )
        assert order(db, ref).status == "cancelled"


@pytest.mark.parametrize("same_preview", [True, False])
def test_concurrent_cancellation_applies_once(client, demo, same_preview):
    headers = headers_for(client, demo)
    first = preview(client, headers).json()["id"]
    second = first if same_preview else preview(client, headers).json()["id"]
    start = Barrier(2)

    def submit(action):
        start.wait(timeout=5)
        return confirm(client, headers, action)

    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(submit, (first, second)))
    assert sorted(result.status_code for result in results) == ([200, 200] if same_preview else [200, 409])
    if same_preview:
        assert results[0].json() == results[1].json()
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(PaymentAdjustment)) == 1
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "cancellation_applied"
        )) == 1


def test_transaction_failure_rolls_back_all_business_changes(client, demo):
    headers = headers_for(client, demo)
    action = preview(client, headers).json()["id"]
    observed = []

    def fail_after_flush(db):
        if any(isinstance(row, AuditEvent) and row.action == "cancellation_applied" for row in db.new):
            db.flush()
            observed.append(order(db, PROCESSING).status)
            observed.append(db.scalar(select(func.count()).select_from(PaymentAdjustment)))
            raise RuntimeError("simulated persistence failure")

    event.listen(Session, "before_commit", fail_after_flush)
    try:
        with TestClient(app, raise_server_exceptions=False) as failure_client:
            assert confirm(failure_client, headers, action).status_code == 500
    finally:
        event.remove(Session, "before_commit", fail_after_flush)
    assert observed == ["cancelled", 1]
    with Session(demo[0]) as db:
        assert order(db, PROCESSING).status == "processing"
        assert db.get(Cancellation, action).applied_at is None
        assert db.scalar(select(func.count()).select_from(PaymentAdjustment)) == 0
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "cancellation_applied"
        )) == 0
    assert confirm(client, headers, action).status_code == 200


def test_ticket_staff_assignment_and_audit(client, demo):
    customer = headers_for(client, demo)
    other_customer = headers_for(client, demo, RIVER)
    first_agent = staff_headers(client, demo, "primary")
    second_agent = staff_headers(client, demo, "secondary")
    thread = conversation(client, customer)
    assert client.post(
        f"{API}/conversations/{thread}/messages", headers=customer, json={"text": "Fictional question."},
    ).status_code == 201
    key = uuid4()
    result = new_ticket(client, customer, thread, DELIVERED, key)
    assert result.status_code == 200
    assert new_ticket(client, customer, thread, DELIVERED, key).json() == result.json()
    assert new_ticket(client, customer, thread, PROCESSING, key).status_code == 409
    identifier = result.json()["id"]
    endpoint = f"{API}/staff/tickets/{identifier}"
    assert client.get(f"{API}/tickets/{identifier}", headers=other_customer).status_code == 404
    assert client.get(f"{API}/staff/tickets", headers=first_agent).json()[0]["id"] == identifier
    assert client.get(f"{endpoint}/messages", headers=first_agent).status_code == 404
    assert client.post(f"{endpoint}/resolve", headers=first_agent).status_code == 404
    assert client.post(f"{endpoint}/claim", headers=first_agent).json()["status"] == "assigned"
    assert client.get(f"{API}/staff/tickets", headers=second_agent).json() == []
    assert client.post(f"{endpoint}/claim", headers=second_agent).status_code == 404
    assert client.get(f"{endpoint}/messages", headers=second_agent).status_code == 404
    messages = client.get(f"{endpoint}/messages", headers=first_agent).json()["messages"]
    assert messages[0]["text"] == "Fictional question."
    assert client.post(f"{endpoint}/resolve", headers=first_agent).json()["status"] == "resolved"
    assert client.get(f"{API}/tickets/{identifier}", headers=customer).json()["status"] == "resolved"
    with Session(demo[0]) as db:
        events = db.scalars(select(AuditEvent).where(
            AuditEvent.resource_ref == identifier
        ).order_by(AuditEvent.id)).all()
        assert [row.action for row in events] == ["ticket_opened", "ticket_claimed", "ticket_resolved"]
        assert events[0].actor_id != events[1].actor_id == events[2].actor_id


def test_concurrent_staff_claim_has_one_owner(client, demo):
    customer = headers_for(client, demo)
    first_agent = staff_headers(client, demo, "first")
    second_agent = staff_headers(client, demo, "second")
    ticket = new_ticket(client, customer, conversation(client, customer)).json()["id"]
    start = Barrier(2)

    def claim(headers):
        start.wait(timeout=5)
        return client.post(f"{API}/staff/tickets/{ticket}/claim", headers=headers)

    with ThreadPoolExecutor(2) as executor:
        results = list(executor.map(claim, (first_agent, second_agent)))
    assert sorted(result.status_code for result in results) == [200, 404]
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "ticket_claimed"
        )) == 1


def test_migration_preserves_phase1_records(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_DB_PATH", str(tmp_path / "original.sqlite3"))
    config = Config(ROOT / "alembic.ini")
    command.upgrade(config, "0001")
    engine = make_engine(database_path())
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, login, password_hash, role, active) VALUES (1, 'test', 'test', 'customer', 1)"
            )
            db.exec_driver_sql(
                "INSERT INTO orders (id, customer_id, public_ref, status, placed_at, total_minor, currency)"
                " VALUES (1, 1, 'ORIGINAL', 'processing', 1, 2, 'USD')"
            )
            db.exec_driver_sql(
                "INSERT INTO order_items (id, order_id, sku, quantity, paid_minor) VALUES (1, 1, 'SKU', 1, 2)"
            )
            db.exec_driver_sql(
                "INSERT INTO payments (order_id, simulated_ref, status, amount_minor, currency, recorded_at)"
                " VALUES (1, 'PAY', 'pending', 2, 'USD', 1)"
            )
            db.exec_driver_sql(
                "INSERT INTO conversations (id, customer_id, created_at) VALUES ('existing-thread', 1, 1)"
            )
            db.exec_driver_sql(
                "INSERT INTO messages (conversation_id, author, text, created_at)"
                " VALUES ('existing-thread', 'customer', 'Saved before upgrade', 1)"
            )
        command.upgrade(config, "head")
        command.check(config)
        with Session(engine) as db:
            assert order(db, "ORIGINAL").status == "processing"
            assert db.get(OrderItem, 1).return_excluded is False
            assert db.scalar(select(Payment)).order_id == 1
            assert db.connection().exec_driver_sql("SELECT text FROM messages").scalar() == "Saved before upgrade"
    finally:
        engine.dispose()
