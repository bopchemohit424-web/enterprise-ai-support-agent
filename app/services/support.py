from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.phase2_models import SupportTicket
from app.services.unit_of_work import BusinessError, audit


def open_ticket(
    db: Session, *, customer: int, conversation_id: str, order_id: int | None,
    case_key: str, reason: str, now: int,
) -> SupportTicket:
    existing = db.scalar(select(SupportTicket).where(
        SupportTicket.conversation_id == conversation_id,
        SupportTicket.case_key == case_key,
    ))
    if existing is not None:
        return existing

    ticket = SupportTicket(
        id=str(uuid4()), conversation_id=conversation_id, customer_id=customer,
        order_id=order_id, case_key=case_key, reason=reason, status="open", created_at=now,
    )
    db.add(ticket)
    audit(db, customer, "ticket_opened", ticket.id, reason, now)
    return ticket


def customer_ticket(db: Session, customer: int, ticket_id: str) -> SupportTicket:
    ticket = db.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket_id, SupportTicket.customer_id == customer,
    ))
    if ticket is None:
        raise BusinessError(404, "ticket_not_found")
    return ticket


def queue(db: Session, staff: int, limit: int, after: str | None):
    query = select(SupportTicket).where(or_(
        SupportTicket.status == "open", SupportTicket.assigned_staff_id == staff,
    ))
    if after is not None:
        query = query.where(SupportTicket.id > after)
    return db.scalars(query.order_by(SupportTicket.id).limit(limit)).all()


def claim(db: Session, staff: int, ticket_id: str, now: int) -> SupportTicket:
    ticket = db.get(SupportTicket, ticket_id)
    if ticket is None or (ticket.assigned_staff_id not in (None, staff)):
        raise BusinessError(404, "ticket_not_found")
    if ticket.status == "open":
        ticket.status = "assigned"
        ticket.assigned_staff_id = staff
        audit(db, staff, "ticket_claimed", ticket.id, "assigned", now)
    return ticket


def assigned_ticket(db: Session, staff: int, ticket_id: str) -> SupportTicket:
    ticket = db.scalar(select(SupportTicket).where(
        SupportTicket.id == ticket_id, SupportTicket.assigned_staff_id == staff,
    ))
    if ticket is None:
        raise BusinessError(404, "ticket_not_found")
    return ticket


def resolve(db: Session, staff: int, ticket_id: str, now: int) -> SupportTicket:
    ticket = assigned_ticket(db, staff, ticket_id)
    if ticket.status == "assigned":
        ticket.status = "resolved"
        ticket.resolved_at = now
        audit(db, staff, "ticket_resolved", ticket.id, "resolved", now)
    return ticket
