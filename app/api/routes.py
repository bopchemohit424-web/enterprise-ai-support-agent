from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import delete

from app.api.dependencies import Customer, Database, bearer, unauthorized
from app.api.schemas import (
    AccessToken, ConversationView, HistoryPage, Login, MessageView, NewMessage,
    PaymentStatusView, TrackingView,
)
from app.core.security import TOKEN_LIFETIME, authenticate, digest
from app.models import LoginSession
from app.services import conversations, orders


router = APIRouter(prefix="/api/v1")
OrderRef = Annotated[str, Path(min_length=1, max_length=32)]
PageLimit = Annotated[int, Query(ge=1, le=100)]


@router.post("/auth/token", response_model=AccessToken)
def login(body: Login, db: Database, response: Response):
    token = authenticate(db, body.login, body.password)
    if token is None:
        raise unauthorized()
    response.headers["Cache-Control"] = "no-store"
    return AccessToken(access_token=token, expires_in=TOKEN_LIFETIME)


@router.delete("/auth/session", status_code=204)
def revoke_session(
    db: Database, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    if credentials is None or len(credentials.credentials) != 43 or not credentials.credentials.isascii():
        raise unauthorized()
    db.execute(delete(LoginSession).where(LoginSession.token_digest == digest(credentials.credentials)))
    db.commit()
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/orders/{order_ref}/tracking", response_model=TrackingView)
def track_order(order_ref: OrderRef, db: Database, customer: Customer):
    order = orders.find(db, customer, order_ref)
    if order is None:
        raise HTTPException(404, "Order not found")
    return orders.tracking(db, order)


@router.get("/orders/{order_ref}/payment", response_model=PaymentStatusView)
def order_payment(order_ref: OrderRef, db: Database, customer: Customer):
    order = orders.find(db, customer, order_ref)
    if order is None:
        raise HTTPException(404, "Order not found")
    return orders.payment_status(db, order)


@router.post("/conversations", response_model=ConversationView, status_code=201)
def create_conversation(db: Database, customer: Customer):
    return conversations.create(db, customer)


@router.get("/conversations", response_model=list[ConversationView])
def list_conversations(db: Database, customer: Customer, after: UUID | None = None, limit: PageLimit = 50):
    return conversations.list_owned(db, customer, str(after) if after else None, limit)


@router.post("/conversations/{conversation_id}/messages", response_model=MessageView, status_code=201)
def append_message(conversation_id: UUID, body: NewMessage, db: Database, customer: Customer):
    conversation = conversations.find(db, customer, str(conversation_id))
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    return conversations.append(db, conversation, body.text)


@router.get("/conversations/{conversation_id}/messages", response_model=HistoryPage)
def read_history(
    conversation_id: UUID, db: Database, customer: Customer,
    after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0, limit: PageLimit = 50,
):
    conversation = conversations.find(db, customer, str(conversation_id))
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    messages, next_cursor = conversations.page(db, conversation, after, limit)
    return HistoryPage(messages=messages, next_cursor=next_cursor)
