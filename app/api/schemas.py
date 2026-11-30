from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    login: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class AccessToken(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class ShipmentEventView(BaseModel):
    status: str
    occurred_at: datetime


class ShipmentView(BaseModel):
    tracking_ref: str
    status: str
    updated_at: datetime
    events: list[ShipmentEventView]


class TrackingView(BaseModel):
    order_ref: str
    status: str
    last_recorded_at: datetime
    shipments: list[ShipmentView]


class PaymentView(BaseModel):
    status: str
    amount_minor: int
    currency: str
    recorded_at: datetime


class PaymentStatusView(BaseModel):
    order_ref: str
    status: str
    latest_payment: PaymentView | None


class ConversationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime


class NewMessage(Input):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class MessageView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    author: str
    text: str
    created_at: datetime


class HistoryPage(BaseModel):
    messages: list[MessageView]
    next_cursor: int | None
