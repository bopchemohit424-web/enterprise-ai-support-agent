from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.api.schemas import Input


class ItemView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    sku: str
    quantity: int
    return_excluded: bool


class EligibilityRequest(Input):
    conversation_id: UUID
    quantity: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)]


class EligibilityView(BaseModel):
    status: Literal["eligible", "ineligible", "needs_review"]
    reason: str
    policy_version: str
    estimated_refund_minor: int | None
    currency: str
    ticket_id: UUID | None


class CancellationRequest(Input):
    request_id: UUID


class Confirmation(Input):
    confirmed: StrictBool


class CancellationView(BaseModel):
    id: UUID
    order_ref: str
    expected_status: str
    effect: str
    amount_minor: int
    currency: str
    expires_at: datetime
    applied_at: datetime | None


class TicketRequest(Input):
    conversation_id: UUID
    request_id: UUID
    order_ref: Annotated[str, Field(min_length=1, max_length=32)] | None = None


class TicketView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    status: str
    reason: str
    created_at: datetime
    resolved_at: datetime | None
