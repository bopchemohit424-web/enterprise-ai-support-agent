from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ChatMemory(Base):
    __tablename__ = "chat_memory"

    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    context_json: Mapped[str] = mapped_column(Text)


class ChatTurn(Base):
    __tablename__ = "chat_turns"

    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"), unique=True)
    response_json: Mapped[str | None] = mapped_column(Text)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int | None]
    llm_calls: Mapped[int] = mapped_column(
        CheckConstraint("llm_calls BETWEEN 0 AND 2", name="chat_llm_budget"), server_default=text("0"),
    )
    __table_args__ = (
        CheckConstraint(
            "(lease_token IS NULL) = (lease_until IS NULL)", name="chat_lease_pair",
        ),
        CheckConstraint(
            "response_json IS NULL OR lease_token IS NULL", name="chat_completed_unleased",
        ),
        Index(
            "uq_chat_pending_conversation", "conversation_id", unique=True,
            sqlite_where=text("response_json IS NULL"),
        ),
    )


class ChatCancellationBinding(Base):
    __tablename__ = "chat_cancellation_bindings"

    cancellation_id: Mapped[str] = mapped_column(ForeignKey("cancellations.id"), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"))
