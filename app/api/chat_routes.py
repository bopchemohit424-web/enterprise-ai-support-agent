import logging
import os
from contextlib import nullcontext
from importlib.util import find_spec
from math import ceil
from time import time
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from app.agent.chat_schemas import ChatRequest, TurnHistoryPage, TurnView
from app.agent.fake_provider import FakeProvider, Provider
from app.agent.groq_provider import ProviderError, configured_groq
from app.agent.rag_client import RagUnavailable
from app.api.business_routes import cancellation_view
from app.api.business_schemas import CancellationView, Confirmation
from app.api.dependencies import Customer, Database
from app.api.routes import OrderRef, PageLimit
from app.services import cancellation, chat_turns
from app.services.unit_of_work import BusinessError, write_transaction

router = APIRouter(prefix="/api/v1/conversations")
logger = logging.getLogger(__name__)


def offline_provider() -> Provider | None:
    mode = os.environ.get("SUPPORT_LLM_PROVIDER", "fake")
    if mode == "fake":
        return FakeProvider()
    if mode == "groq":
        return None
    raise BusinessError(503, "llm_invalid_provider_mode")


@router.post("/{conversation_id}/turns", response_model=TurnView)
def create_turn(
    conversation_id: UUID, body: ChatRequest, request: Request, db: Database, customer: Customer,
    provider: Annotated[Provider | None, Depends(offline_provider)],
):
    chat_turns.check_conversation(db, customer, str(conversation_id))
    if find_spec("langgraph") is None:
        raise BusinessError(503, "chat_dependency_unavailable")

    from app.agent.graph import TurnRuntime, run_turn

    conversation = str(conversation_id)
    request_id = str(body.request_id)
    try:
        reservation = chat_turns.reserve(db, customer, conversation, body)
    except chat_turns.PendingChatTurn as error:
        raise HTTPException(409, detail={"code": str(error), "request_id": error.request_id}) from error
    if isinstance(reservation, TurnView):
        return reservation

    def persist(call, evidence):
        # LangGraph can run a node on its own thread. Give that node its own session.
        with Session(request.app.state.engine) as tool_db:
            return chat_turns.complete(tool_db, customer, conversation, request_id, reservation, call, evidence)

    def reserve_call():
        with Session(request.app.state.engine) as call_db:
            return chat_turns.reserve_llm_call(call_db, customer, conversation, request_id, reservation.token)

    try:
        with (configured_groq(reserve_call=reserve_call) if provider is None else nullcontext(provider)) as active:
            answer = run_turn(
                body.text, reservation.memory,
                TurnRuntime(active, request.app.state.rag_worker, persist),
            )
    except Exception as error:
        try:
            chat_turns.release(db, customer, conversation, request_id, reservation.token)
        except Exception:
            logger.warning("Could not release the chat lease; it will expire for retry.")
        if isinstance(error, RagUnavailable):
            raise BusinessError(503, "policy_worker_unavailable") from error
        if isinstance(error, ProviderError):
            if error.retry_after is not None:
                raise HTTPException(
                    error.status, detail=error.code, headers={"Retry-After": str(ceil(error.retry_after))},
                ) from error
            raise BusinessError(error.status, error.code) from error
        raise
    return TurnView(request_id=body.request_id, status="completed", answer=answer)


@router.get("/{conversation_id}/turns/{request_id}", response_model=TurnView)
def get_turn(conversation_id: UUID, request_id: UUID, db: Database, customer: Customer, response: Response):
    turn = chat_turns.read(db, customer, str(conversation_id), str(request_id))
    if turn.status == "pending":
        response.status_code = 202
    return turn


@router.get("/{conversation_id}/turns", response_model=TurnHistoryPage)
def list_turns(
    conversation_id: UUID, db: Database, customer: Customer, response: Response,
    after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0, limit: PageLimit = 50,
):
    response.headers["Cache-Control"] = "no-store"
    return chat_turns.history(db, customer, str(conversation_id), after, limit)


@router.post(
    "/{conversation_id}/orders/{order_ref}/cancellations/{action_id}/confirm",
    response_model=CancellationView,
)
def confirm_chat_cancellation(
    conversation_id: UUID, order_ref: OrderRef, action_id: UUID,
    body: Confirmation, db: Database, customer: Customer,
):
    with write_transaction(db, customer, "customer"):
        conversation = str(conversation_id)
        chat_turns.check_conversation(db, customer, conversation)
        if not body.confirmed:
            raise BusinessError(409, "confirmation_required")
        action = cancellation.confirm(
            db, customer=customer, order_ref=order_ref, action_id=str(action_id),
            conversation_id=conversation, now=int(time()),
        )
        return cancellation_view(action, order_ref)
