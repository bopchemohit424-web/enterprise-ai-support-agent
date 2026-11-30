from time import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query
from sqlalchemy import select

from app.api.business_schemas import (
    CancellationRequest, CancellationView, Confirmation, EligibilityRequest,
    EligibilityView, ItemView, TicketRequest, TicketView,
)
from app.api.dependencies import Customer, Database, Staff
from app.api.routes import OrderRef, PageLimit
from app.api.schemas import HistoryPage
from app.domain.returns import POLICY_VERSION
from app.models import Conversation, OrderItem
from app.phase2_models import Cancellation
from app.services import cancellation, conversations, eligibility, orders, support
from app.services.unit_of_work import BusinessError, write_transaction


router = APIRouter(prefix="/api/v1")
ItemId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Cursor = Annotated[int, Query(ge=0, le=2**63 - 1)]


def owned_order(db: Database, customer: int, order_ref: str):
    order = orders.find(db, customer, order_ref)
    if order is None:
        raise BusinessError(404, "order_not_found")
    return order


def owned_conversation(db: Database, customer: int, conversation_id: UUID):
    conversation = conversations.find(db, customer, str(conversation_id))
    if conversation is None:
        raise BusinessError(404, "conversation_not_found")
    return conversation


def cancellation_view(action: Cancellation, order_ref: str) -> CancellationView:
    return CancellationView(
        id=action.id, order_ref=order_ref, expected_status=action.expected_status,
        effect=action.effect, amount_minor=action.amount_minor, currency=action.currency,
        expires_at=action.expires_at, applied_at=action.applied_at,
    )


@router.get("/orders/{order_ref}/items", response_model=list[ItemView])
def list_items(order_ref: OrderRef, db: Database, customer: Customer):
    order = owned_order(db, customer, order_ref)
    return db.scalars(select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)).all()


@router.post("/orders/{order_ref}/items/{item_id}/eligibility", response_model=EligibilityView)
def assess_item(order_ref: OrderRef, item_id: ItemId, body: EligibilityRequest, db: Database, customer: Customer):
    with write_transaction(db, customer, "customer"):
        now = int(time())
        order = owned_order(db, customer, order_ref)
        conversation = owned_conversation(db, customer, body.conversation_id)
        item = db.scalar(select(OrderItem).where(
            OrderItem.id == item_id, OrderItem.order_id == order.id,
        ))
        if item is None:
            raise BusinessError(404, "item_not_found")

        decision, ticket_id = eligibility.assess_for_conversation(
            db, order, item, body.quantity, customer=customer, conversation_id=conversation.id, now=now,
        )
        return EligibilityView(
            status=decision.status, reason=decision.reason, policy_version=POLICY_VERSION,
            estimated_refund_minor=decision.amount_minor, currency=order.currency, ticket_id=ticket_id,
        )


@router.post("/orders/{order_ref}/cancellations", response_model=CancellationView)
def preview_cancellation(order_ref: OrderRef, body: CancellationRequest, db: Database, customer: Customer):
    with write_transaction(db, customer, "customer"):
        action = cancellation.preview(
            db, customer=customer, order_ref=order_ref, request_id=str(body.request_id), now=int(time()),
        )
        return cancellation_view(action, order_ref)


@router.post("/orders/{order_ref}/cancellations/{action_id}/confirm", response_model=CancellationView)
def confirm_cancellation(
    order_ref: OrderRef, action_id: UUID, body: Confirmation, db: Database, customer: Customer,
):
    if not body.confirmed:
        raise BusinessError(409, "confirmation_required")
    with write_transaction(db, customer, "customer"):
        action = cancellation.confirm(
            db, customer=customer, order_ref=order_ref, action_id=str(action_id), now=int(time()),
        )
        return cancellation_view(action, order_ref)


@router.post("/tickets", response_model=TicketView)
def request_support(body: TicketRequest, db: Database, customer: Customer):
    with write_transaction(db, customer, "customer"):
        conversation = owned_conversation(db, customer, body.conversation_id)
        order_id = None
        if body.order_ref is not None:
            order_id = owned_order(db, customer, body.order_ref).id
        ticket = support.open_ticket(
            db, customer=customer, conversation_id=conversation.id, order_id=order_id,
            case_key=f"manual:{body.request_id}", reason="customer_requested", now=int(time()),
        )
        if ticket.order_id != order_id:
            raise BusinessError(409, "ticket_request_conflict")
        return ticket


@router.get("/tickets/{ticket_id}", response_model=TicketView)
def read_ticket(ticket_id: UUID, db: Database, customer: Customer):
    return support.customer_ticket(db, customer, str(ticket_id))


@router.get("/staff/tickets", response_model=list[TicketView])
def staff_queue(db: Database, staff: Staff, after: UUID | None = None, limit: PageLimit = 50):
    return support.queue(db, staff, limit, str(after) if after else None)


@router.post("/staff/tickets/{ticket_id}/claim", response_model=TicketView)
def claim_ticket(ticket_id: UUID, db: Database, staff: Staff):
    with write_transaction(db, staff, "staff"):
        return support.claim(db, staff, str(ticket_id), int(time()))


@router.get("/staff/tickets/{ticket_id}/messages", response_model=HistoryPage)
def ticket_transcript(
    ticket_id: UUID, db: Database, staff: Staff, after: Cursor = 0, limit: PageLimit = 50,
):
    ticket = support.assigned_ticket(db, staff, str(ticket_id))
    conversation = db.get(Conversation, ticket.conversation_id)
    messages, next_cursor = conversations.page(db, conversation, after, limit)
    return HistoryPage(messages=messages, next_cursor=next_cursor)


@router.post("/staff/tickets/{ticket_id}/resolve", response_model=TicketView)
def resolve_ticket(ticket_id: UUID, db: Database, staff: Staff):
    with write_transaction(db, staff, "staff"):
        return support.resolve(db, staff, str(ticket_id), int(time()))
