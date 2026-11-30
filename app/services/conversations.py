from time import time
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Conversation, Message


def create(db: Session, customer_id: int) -> Conversation:
    conversation = Conversation(id=str(uuid4()), customer_id=customer_id, created_at=int(time()))
    db.add(conversation)
    db.commit()
    return conversation


def owned(customer_id: int):
    return select(Conversation).where(Conversation.customer_id == customer_id)


def find(db: Session, customer_id: int, conversation_id: str) -> Conversation | None:
    return db.scalar(owned(customer_id).where(Conversation.id == conversation_id))


def list_owned(db: Session, customer_id: int, after: str | None, limit: int):
    query = owned(customer_id)
    if after is not None:
        query = query.where(Conversation.id > after)
    return db.scalars(query.order_by(Conversation.id).limit(limit)).all()


def append(db: Session, conversation: Conversation, text: str) -> Message:
    message = Message(
        conversation_id=conversation.id, author="customer", text=text, created_at=int(time())
    )
    db.add(message)
    db.commit()
    return message


def page(db: Session, conversation: Conversation, after: int, limit: int):
    rows = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id, Message.id > after)
        .order_by(Message.id).limit(limit + 1)
    ).all()
    return rows[:limit], rows[limit - 1].id if len(rows) > limit else None
