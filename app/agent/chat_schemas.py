from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter

from app.api.business_schemas import CancellationView, EligibilityView
from app.api.schemas import Input, PaymentStatusView, TrackingView
from app.rag.protocol import Query, SearchResult, WireModel

Intent = Literal["track", "payment", "eligibility", "policy", "cancel_preview", "clarify", "unsupported"]
MAX_LLM_CALLS = 2
OrderIntent = Literal["track", "payment", "eligibility"]
OrderRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,31}$")]
Item = Annotated[int, Field(ge=1, le=2**63 - 1)]
Quantity = Annotated[int, Field(ge=1, le=2**31 - 1)]


class ChatRequest(Input):
    request_id: UUID
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class Memory(WireModel):
    last_order: OrderRef | None = None
    last_item: Item | None = None
    pending: OrderIntent | None = None
    pending_order: OrderRef | None = None
    pending_item: Item | None = None
    pending_quantity: Quantity | None = None


class OrderCall(WireModel):
    intent: Literal["track", "payment"]
    order_ref: OrderRef | None = None


class EligibilityCall(WireModel):
    intent: Literal["eligibility"]
    order_ref: OrderRef | None = None
    item_id: Item | None = None
    quantity: Quantity | None = None


class PolicyCall(WireModel):
    intent: Literal["policy"]
    query: Query


class CancellationPreviewCall(WireModel):
    intent: Literal["cancel_preview"]
    order_ref: OrderRef


class Clarify(WireModel):
    intent: Literal["clarify"]
    reason: Literal["ambiguous_order", "ambiguous_intent", "unknown_intent", "invalid_arguments"]
    pending: OrderIntent | None = None


class Unsupported(WireModel):
    intent: Literal["unsupported"]


Call = Annotated[
    OrderCall | EligibilityCall | PolicyCall | CancellationPreviewCall | Clarify | Unsupported,
    Field(discriminator="intent"),
]
CALL = TypeAdapter(Call)


class Answer(BaseModel):
    status: Literal[
        "answered", "clarification", "insufficient_evidence", "unsupported",
        "requires_confirmation", "denied", "temporarily_unavailable",
    ]
    intent: Intent
    message: str
    tracking: TrackingView | None = None
    payment: PaymentStatusView | None = None
    eligibility: EligibilityView | None = None
    policy: SearchResult | None = None
    cancellation_preview: CancellationView | None = None
    reason: str | None = None


class TurnView(BaseModel):
    request_id: UUID
    status: Literal["pending", "completed"]
    answer: Answer | None = None


class TurnHistoryEntry(BaseModel):
    message_id: int
    turn: TurnView


class TurnHistoryPage(BaseModel):
    turns: list[TurnHistoryEntry]
    next_cursor: int | None
