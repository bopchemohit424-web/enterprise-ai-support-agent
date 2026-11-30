"""Persist a single recoverable chat turn per conversation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from time import time
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import chat_tools
from app.agent.chat_schemas import MAX_LLM_CALLS, Answer, Call, ChatRequest, Memory, TurnHistoryEntry, TurnHistoryPage, TurnView
from app.chat_models import ChatCancellationBinding, ChatMemory, ChatTurn
from app.models import Message
from app.phase2_models import Cancellation
from app.rag.protocol import SearchResult
from app.services.conversations import find
from app.services.unit_of_work import BusinessError, write_transaction

LEASE_SECONDS = 30


@dataclass(frozen=True)
class Reservation:
    token: str
    memory: Memory


class PendingChatTurn(Exception):
    def __init__(self, request_id: str):
        self.request_id = request_id
        super().__init__("chat_turn_pending")


def check_conversation(db: Session, customer: int, conversation: str) -> None:
    if find(db, customer, conversation) is None:
        raise BusinessError(404, "conversation_not_found")


def read(db: Session, customer: int, conversation: str, request_id: str) -> TurnView:
    check_conversation(db, customer, conversation)
    turn = db.get(ChatTurn, (conversation, request_id))
    if turn is None:
        raise BusinessError(404, "chat_turn_not_found")
    if turn.response_json is None:
        return TurnView(request_id=request_id, status="pending")
    return TurnView.model_validate_json(turn.response_json)


def history(db: Session, customer: int, conversation: str, after: int, limit: int) -> TurnHistoryPage:
    check_conversation(db, customer, conversation)
    rows = db.scalars(select(ChatTurn).where(
        ChatTurn.conversation_id == conversation, ChatTurn.message_id > after,
    ).order_by(ChatTurn.message_id).limit(limit + 1)).all()
    entries = [
        TurnHistoryEntry(message_id=row.message_id, turn=(
            TurnView.model_validate_json(row.response_json) if row.response_json is not None
            else TurnView(request_id=row.request_id, status="pending")
        ))
        for row in rows[:limit]
    ]
    previews = [
        entry.turn.answer.cancellation_preview for entry in entries
        if entry.turn.answer and entry.turn.answer.cancellation_preview
    ]
    if previews:
        applied = {
            action.id: action.applied_at for action in db.scalars(select(Cancellation)
            .join(ChatCancellationBinding, ChatCancellationBinding.cancellation_id == Cancellation.id)
            .where(
                ChatCancellationBinding.conversation_id == conversation,
                Cancellation.customer_id == customer, Cancellation.id.in_([str(preview.id) for preview in previews]),
            ))
        }
        for preview in previews:
            if applied.get(str(preview.id)) is not None:
                preview.applied_at = datetime.fromtimestamp(applied[str(preview.id)], UTC)
    return TurnHistoryPage(turns=entries, next_cursor=entries[-1].message_id if len(rows) > limit else None)


def reserve(db: Session, customer: int, conversation: str, request: ChatRequest) -> Reservation | TurnView:
    request_id = str(request.request_id)
    with write_transaction(db, customer, "customer"):
        check_conversation(db, customer, conversation)
        now = int(time())
        turn = db.get(ChatTurn, (conversation, request_id))
        if turn is not None:
            if db.get(Message, turn.message_id).text != request.text:
                raise BusinessError(409, "chat_request_conflict")
            if turn.response_json is not None:
                return TurnView.model_validate_json(turn.response_json)
            if turn.lease_until is not None and turn.lease_until > now:
                raise PendingChatTurn(request_id)
            if turn.llm_calls >= MAX_LLM_CALLS:
                return complete_unavailable(db, turn, now)
        else:
            pending = db.scalar(select(ChatTurn.request_id).where(
                ChatTurn.conversation_id == conversation, ChatTurn.response_json.is_(None),
            ))
            if pending is not None:
                raise PendingChatTurn(pending)
            message = Message(conversation_id=conversation, author="customer", text=request.text, created_at=now)
            db.add(message)
            db.flush()
            turn = ChatTurn(conversation_id=conversation, request_id=request_id, message_id=message.id)
            db.add(turn)
        turn.lease_token = str(uuid4())
        turn.lease_until = now + LEASE_SECONDS
        record = db.get(ChatMemory, conversation)
        memory = Memory.model_validate_json(record.context_json) if record is not None else Memory()
        return Reservation(turn.lease_token, memory)


def complete(
    db: Session, customer: int, conversation: str, request_id: str, reservation: Reservation,
    call: Call, evidence: SearchResult | None,
) -> Answer:
    with write_transaction(db, customer, "customer"):
        check_conversation(db, customer, conversation)
        now = int(time())
        turn = active_turn(db, conversation, request_id, reservation.token, now)

        answer, memory = chat_tools.execute(
            db, call, reservation.memory, evidence, customer=customer, conversation=conversation, now=now,
        )
        db.add(Message(conversation_id=conversation, author="assistant", text=answer.message, created_at=now))
        record = db.get(ChatMemory, conversation)
        if record is None:
            db.add(ChatMemory(conversation_id=conversation, context_json=memory.model_dump_json()))
        else:
            record.context_json = memory.model_dump_json()
        turn.response_json = TurnView(request_id=request_id, status="completed", answer=answer).model_dump_json()
        turn.lease_token = None
        turn.lease_until = None
        return answer


def active_turn(db: Session, conversation: str, request_id: str, token: str, now: int) -> ChatTurn:
    turn = db.get(ChatTurn, (conversation, request_id))
    if turn is None or turn.lease_token != token or turn.lease_until is None or turn.lease_until <= now:
        raise BusinessError(409, "chat_lease_expired")
    return turn


def reserve_llm_call(db: Session, customer: int, conversation: str, request_id: str, token: str) -> bool:
    with write_transaction(db, customer, "customer"):
        check_conversation(db, customer, conversation)
        turn = active_turn(db, conversation, request_id, token, int(time()))
        if turn.llm_calls >= MAX_LLM_CALLS:
            return False
        turn.llm_calls += 1
        return True


def complete_unavailable(db: Session, turn: ChatTurn, now: int) -> TurnView:
    answer = Answer(
        status="temporarily_unavailable", intent="unsupported", reason="llm_call_budget_exhausted",
        message="The model could not complete this turn. Start a new request to try again.",
    )
    db.add(Message(
        conversation_id=turn.conversation_id, author="assistant", text=answer.message, created_at=now,
    ))
    result = TurnView(request_id=turn.request_id, status="completed", answer=answer)
    turn.response_json = result.model_dump_json()
    turn.lease_token = None
    turn.lease_until = None
    return result


def release(db: Session, customer: int, conversation: str, request_id: str, token: str) -> None:
    with write_transaction(db, customer, "customer"):
        turn = db.get(ChatTurn, (conversation, request_id))
        if turn is not None and turn.lease_token == token:
            if turn.llm_calls >= MAX_LLM_CALLS:
                complete_unavailable(db, turn, int(time()))
            else:
                turn.lease_token = None
                turn.lease_until = None
