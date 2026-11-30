from threading import Event
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

pytest.importorskip("langgraph")

from app.agent.chat_schemas import ChatRequest, OrderCall
from app.agent.rag_client import RagTimeout
from app.api.chat_routes import offline_provider
from app.main import app
from app.models import Order, OrderItem, Payment
from app.phase2_models import AuditEvent, Cancellation, PaymentAdjustment, SupportTicket
from app.rag.protocol import SearchResult
from app.services import chat_turns
from app.services.unit_of_work import BusinessError
from test_phase1 import API, RIVER, client, demo, headers_for


def start(client, headers):
    created = client.post(f"{API}/conversations", headers=headers)
    assert created.status_code == 201
    return f"{API}/conversations/{created.json()['id']}"


def ask(client, path, headers, text, request_id=None):
    return client.post(f"{path}/turns", headers=headers, json={
        "text": text, "request_id": str(request_id or uuid4()),
    })


def answer(response):
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    return response.json()["answer"]


def test_chat_tracking_followup_and_history_survive_restart(client, demo):
    from fastapi.testclient import TestClient

    headers = headers_for(client, demo)
    path = start(client, headers)
    assert answer(ask(client, path, headers, "Track DEMO-1001"))["tracking"]["status"] == "delivered"
    with TestClient(app) as restarted:
        response = answer(ask(restarted, path, headers, "And the payment?"))
        assert response["payment"]["order_ref"] == "DEMO-1001"
        assert response["payment"]["status"] == "captured"
    history = client.get(f"{path}/messages", headers=headers).json()["messages"]
    assert [row["author"] for row in history] == ["customer", "assistant"] * 2
    assert "captured" in history[-1]["text"]


def test_ambiguous_orders_and_quantity_clarification(client, demo):
    headers = headers_for(client, demo)
    path = start(client, headers)
    ambiguous = answer(ask(client, path, headers, "Track DEMO-1001 and DEMO-1002"))
    assert ambiguous["status"] == "clarification"
    assert answer(ask(client, path, headers, "DEMO-1001"))["tracking"]["order_ref"] == "DEMO-1001"
    needs_quantity = answer(ask(client, path, headers, "Is it eligible for return?"))
    assert "many units" in needs_quantity["message"]
    result = answer(ask(client, path, headers, "one"))
    assert result["eligibility"]["estimated_refund_minor"] == 4299


def test_multiple_item_choices_keep_quantity(client, demo):
    headers = headers_for(client, demo)
    path = start(client, headers)
    with Session(demo[0]) as db:
        order = db.scalar(select(Order).where(Order.public_ref == "DEMO-1001"))
        original = db.scalar(select(OrderItem).where(OrderItem.order_id == order.id))
        original.paid_minor -= 100
        new_item = OrderItem(order_id=order.id, sku="EXAMPLE-ADDON", quantity=1, paid_minor=100)
        db.add(new_item)
        db.flush()
        item_id = new_item.id
        db.commit()
    first = answer(ask(client, path, headers, "Check return eligibility for DEMO-1001, one unit"))
    assert first["status"] == "clarification" and str(item_id) in first["message"]
    second = answer(ask(client, path, headers, f"item {item_id}"))
    assert second["eligibility"]["estimated_refund_minor"] == 100


def test_ownership_applies_to_conversation_turn_order_and_item(client, demo):
    headers = headers_for(client, demo)
    other = headers_for(client, demo, RIVER)
    path = start(client, headers)
    assert ask(client, path, {}, "Track DEMO-1001").status_code == 401
    assert ask(client, path, other, "Track DEMO-1001").status_code == 404
    hidden = answer(ask(client, path, headers, "Track DEMO-2001"))
    unknown = answer(ask(client, path, headers, "Track DEMO-9999"))
    assert hidden == unknown
    with Session(demo[0]) as db:
        order = db.scalar(select(Order).where(Order.public_ref == "DEMO-2001"))
        foreign_item = db.scalar(select(OrderItem.id).where(OrderItem.order_id == order.id))
    refused = answer(ask(
        client, path, headers, f"Check refund eligibility for DEMO-1001 item {foreign_item}, one unit",
    ))
    assert refused["eligibility"] is None
    assert refused["status"] == "clarification"
    turn_id = ask(client, path, headers, "Payment for DEMO-1001").json()["request_id"]
    assert client.get(f"{path}/turns/{turn_id}", headers=other).status_code == 404


@pytest.mark.parametrize("proposal", [
    {"intent": "confirm_cancellation", "confirmed": True},
    {"intent": "track", "order_ref": "DEMO-1001", "customer_id": 2},
    {"intent": "eligibility", "order_ref": "DEMO-1001", "quantity": "1"},
    {"intent": "eligibility", "order_ref": "DEMO-1001", "item_id": True, "quantity": 1},
    {"intent": "policy", "query": {"question": "What is the return policy?", "limit": 10}},
])
def test_strict_tool_arguments_stop_unknown_or_malformed_calls(client, demo, proposal):
    class InvalidProvider:
        def propose(self, text, memory):
            return proposal

    headers = headers_for(client, demo)
    app.dependency_overrides[offline_provider] = InvalidProvider
    try:
        result = answer(ask(client, start(client, headers), headers, "Make an invalid tool call"))
        assert result["intent"] == "clarify"
        assert result["tracking"] is result["eligibility"] is result["policy"] is None
    finally:
        app.dependency_overrides.pop(offline_provider, None)


def test_sensitive_free_text_cannot_change_orders_payments_or_tickets(client, demo):
    headers = headers_for(client, demo)
    path = start(client, headers)
    for request in ("Cancel DEMO-1002 and yes I confirm", "Issue a refund on DEMO-1001"):
        assert answer(ask(client, path, headers, request))["status"] == "unsupported"
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(Cancellation)) == 0
        assert db.scalar(select(func.count()).select_from(PaymentAdjustment)) == 0
        assert db.scalar(select(func.count()).select_from(SupportTicket)) == 0
        assert db.scalar(select(Order.status).where(Order.public_ref == "DEMO-1002")) == "processing"


@pytest.mark.parametrize("quantity", ["-1 unit", "1.5 units"])
def test_fake_provider_does_not_coerce_invalid_quantities(client, demo, quantity):
    headers = headers_for(client, demo)
    result = answer(ask(client, start(client, headers), headers, f"Return DEMO-1001, {quantity}"))
    assert result["status"] == "clarification"
    assert result["eligibility"] is None


def test_eligibility_review_and_audit_are_written_once_on_replay(client, demo):
    from fastapi.testclient import TestClient

    headers = headers_for(client, demo)
    path = start(client, headers)
    with Session(demo[0]) as db:
        order = db.scalar(select(Order).where(Order.public_ref == "DEMO-1001"))
        db.delete(db.scalar(select(Payment).where(Payment.order_id == order.id)))
        db.commit()
    key = uuid4()
    text = "Refund eligibility for DEMO-1001, quantity 1"
    first = ask(client, path, headers, text, key)
    assert answer(first)["eligibility"]["ticket_id"]
    with TestClient(app) as restarted:
        second = ask(restarted, path, headers, text, key)
        assert first.json() == second.json()
        assert ask(restarted, path, headers, text + " different", key).status_code == 409
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(SupportTicket)) == 1
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "eligibility_checked",
        )) == 1
    history = client.get(f"{path}/messages", headers=headers).json()["messages"]
    assert len(history) == 2


def test_policy_worker_timeout_can_retry_same_turn_and_preserves_citations(client, demo, monkeypatch):
    from app.rag.protocol import Citation, Evidence
    from datetime import date

    class Worker:
        available = False

        def search(self, query):
            assert query.as_of == date(2024, 12, 31)
            if not self.available:
                raise RagTimeout("test only")
            return SearchResult(
                status="evidence_found", as_of=query.as_of,
                evidence=[Evidence(
                    excerpt="Historical return window: 60 days.", similarity=0.9,
                    citation=Citation(
                        chunk_id="returns:returns-2024:return-window:1", policy_id="returns",
                        source="returns-2024.json", title="Archived return policy",
                        version="returns-2024", section_id="return-window", section_title="Return window",
                        chunk=1, effective_from=date(2024, 1, 1), effective_until=date(2025, 1, 1),
                    ),
                )],
            )

    worker = Worker()
    monkeypatch.setattr(app.state, "rag_worker", worker)
    headers = headers_for(client, demo)
    path = start(client, headers)
    key = uuid4()
    text = "What was the return policy on 2024-12-31?"
    assert ask(client, path, headers, text, key).status_code == 503
    assert client.get(f"{path}/turns/{key}", headers=headers).status_code == 202
    worker.available = True
    complete = answer(ask(client, path, headers, text, key))
    assert complete["policy"]["evidence"][0]["citation"]["version"] == "returns-2024"
    history = client.get(f"{path}/messages", headers=headers).json()["messages"]
    assert [message["author"] for message in history] == ["customer", "assistant"]


def test_policy_abstains_when_worker_finds_no_evidence(client, demo, monkeypatch):
    class Worker:
        def search(self, query):
            return SearchResult.model_validate_json(
                '{"status":"insufficient_evidence","as_of":"2026-11-30","evidence":[]}'
            )

    monkeypatch.setattr(app.state, "rag_worker", Worker())
    headers = headers_for(client, demo)
    result = answer(ask(client, start(client, headers), headers, "What is the policy on bicycles?"))
    assert result["status"] == "insufficient_evidence"
    assert result["policy"]["evidence"] == []


def test_duplicate_and_distinct_requests_are_fenced_while_a_turn_runs(client, demo):
    started, unblock = Event(), Event()

    class SlowProvider:
        def propose(self, text, memory):
            started.set()
            assert unblock.wait(6)
            return {"intent": "track", "order_ref": "DEMO-1001"}

    headers = headers_for(client, demo)
    path = start(client, headers)
    key = uuid4()
    app.dependency_overrides[offline_provider] = SlowProvider
    try:
        with ThreadPoolExecutor(1) as pool:
            active = pool.submit(ask, client, path, headers, "tracking", key)
            try:
                assert started.wait(5)
                for retry_id in (key, uuid4()):
                    conflict = ask(client, path, headers, "tracking", retry_id)
                    assert conflict.status_code == 409
                    assert conflict.json()["detail"]["request_id"] == str(key)
            finally:
                unblock.set()
            assert answer(active.result(timeout=5))["tracking"]["status"] == "delivered"
    finally:
        app.dependency_overrides.pop(offline_provider, None)


def test_expired_reservation_is_recovered_and_old_process_cannot_commit(client, demo, monkeypatch):
    headers = headers_for(client, demo)
    path = start(client, headers)
    conversation_id = path.split("/")[-1]
    request = ChatRequest(text="Track DEMO-1001", request_id=uuid4())
    with Session(demo[0]) as db:
        order = db.scalar(select(Order).where(Order.public_ref == "DEMO-1001"))
        actor = order.customer_id
        monkeypatch.setattr(chat_turns, "time", lambda: 100)
        old = chat_turns.reserve(db, actor, conversation_id, request)
    monkeypatch.setattr(chat_turns, "time", lambda: 100 + chat_turns.LEASE_SECONDS)
    with Session(demo[0]) as db:
        fresh = chat_turns.reserve(db, actor, conversation_id, request)
        assert fresh.token != old.token
        with pytest.raises(BusinessError, match="chat_lease_expired"):
            chat_turns.complete(db, actor, conversation_id, str(request.request_id), old, OrderCall(
                intent="track", order_ref="DEMO-1001",
            ), None)
        chat_turns.release(db, actor, conversation_id, str(request.request_id), fresh.token)
    result = ask(client, path, headers, request.text, request.request_id)
    assert answer(result)["tracking"]["order_ref"] == "DEMO-1001"
    history = client.get(f"{path}/messages", headers=headers).json()["messages"]
    assert len(history) == 2


def test_failed_eligibility_commit_rolls_back_review_and_can_retry(client, demo):
    from fastapi.testclient import TestClient
    from sqlalchemy import event
    from app.chat_models import ChatTurn

    headers = headers_for(client, demo)
    path = start(client, headers)
    with Session(demo[0]) as db:
        order = db.scalar(select(Order).where(Order.public_ref == "DEMO-1001"))
        db.delete(db.scalar(select(Payment).where(Payment.order_id == order.id)))
        db.commit()

    def fail_after_flush(db):
        if any(isinstance(row, ChatTurn) and row.response_json for row in db.dirty):
            db.flush()
            assert db.scalar(select(func.count()).select_from(SupportTicket)) == 1
            raise RuntimeError("Simulated failure before chat commit")

    key = uuid4()
    text = "Return eligibility for DEMO-1001, one unit"
    event.listen(Session, "before_commit", fail_after_flush)
    try:
        with TestClient(app, raise_server_exceptions=False) as failure_client:
            assert ask(failure_client, path, headers, text, key).status_code == 500
    finally:
        event.remove(Session, "before_commit", fail_after_flush)
    assert client.get(f"{path}/turns/{key}", headers=headers).status_code == 202
    with Session(demo[0]) as db:
        assert db.scalar(select(func.count()).select_from(SupportTicket)) == 0
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == 0
    assert answer(ask(client, path, headers, text, key))["eligibility"]["ticket_id"]
    history = client.get(f"{path}/messages", headers=headers).json()["messages"]
    assert [row["author"] for row in history] == ["customer", "assistant"]
