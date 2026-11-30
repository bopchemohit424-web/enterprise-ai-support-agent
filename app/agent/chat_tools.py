"""Validated chat calls can reach only these existing service operations."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.chat_schemas import (
    Answer, Call, CancellationPreviewCall, Clarify, EligibilityCall, Memory, PolicyCall, Unsupported,
)
from app.api.business_schemas import CancellationView, EligibilityView
from app.domain.returns import POLICY_VERSION
from app.models import OrderItem
from app.rag.protocol import SearchResult
from app.services import cancellation, eligibility, orders
from app.services.unit_of_work import BusinessError

CLARIFICATIONS = {
    "ambiguous_order": "Please choose one order reference.",
    "ambiguous_intent": "Which would you like to check first? Tracking, payment, or return eligibility?",
    "unknown_intent": "What would you like to check? I can help with tracking, payment, return eligibility, or a policy question.",
    "invalid_arguments": "Please rephrase the request and include valid details.",
}


def execute(
    db: Session, call: Call, memory: Memory, evidence: SearchResult | None,
    *, customer: int, conversation: str, now: int,
) -> tuple[Answer, Memory]:
    if isinstance(call, Unsupported):
        return Answer(
            status="unsupported", intent=call.intent,
            message="Use a direct request for tracking, eligibility, policy search, or a cancellation preview.",
        ), memory
    if isinstance(call, Clarify):
        next_memory = memory
        if call.pending is not None:
            next_memory = Memory(pending=call.pending)
        return Answer(
            status="clarification", intent=call.intent, message=CLARIFICATIONS[call.reason],
        ), next_memory
    if isinstance(call, PolicyCall):
        if evidence is None:
            raise RuntimeError("Policy retrieval did not produce a result")
        if evidence.status == "insufficient_evidence":
            return Answer(
                status="insufficient_evidence", intent=call.intent,
                message="I couldn't find enough policy evidence. Try a more specific policy question.",
                policy=evidence,
            ), memory
        return Answer(
            status="answered", intent=call.intent,
            message=f"Here is the cited policy evidence effective on {evidence.as_of.isoformat()}.",
            policy=evidence,
        ), memory

    if isinstance(call, CancellationPreviewCall):
        try:
            action = cancellation.preview_for_chat(
                db, customer=customer, conversation_id=conversation, order_ref=call.order_ref, now=now,
            )
        except BusinessError as error:
            if error.status not in (404, 409):
                raise
            return Answer(
                status="denied", intent=call.intent, reason=error.reason,
                message="This order could not be previewed for cancellation.",
            ), memory
        return Answer(
            status="requires_confirmation", intent=call.intent,
            message="Review the simulated payment effect and use the separate confirmation request to cancel this order.",
            cancellation_preview=CancellationView(
                id=action.id, order_ref=call.order_ref, expected_status=action.expected_status,
                effect=action.effect, amount_minor=action.amount_minor, currency=action.currency,
                expires_at=action.expires_at, applied_at=action.applied_at,
            ),
        ), memory

    same_pending = memory.pending == call.intent and (
        call.order_ref is None or call.order_ref == memory.pending_order
    )
    ref = call.order_ref or (memory.pending_order if same_pending else None) or memory.last_order
    order = orders.find(db, customer, ref) if ref is not None else None
    if order is None:
        return Answer(
            status="clarification", intent=call.intent, message="Please give me one of your order references.",
        ), Memory(
            pending=call.intent,
            pending_item=call.item_id if isinstance(call, EligibilityCall) else None,
            pending_quantity=call.quantity if isinstance(call, EligibilityCall) else None,
        )

    settled = Memory(
        last_order=order.public_ref,
        last_item=memory.last_item if order.public_ref == memory.last_order else None,
    )
    if call.intent == "track":
        tracking = orders.tracking(db, order)
        return Answer(
            status="answered", intent=call.intent,
            message=f"Order {order.public_ref} is {tracking.status}.", tracking=tracking,
        ), settled
    if call.intent == "payment":
        payment = orders.payment_status(db, order)
        return Answer(
            status="answered", intent=call.intent,
            message=f"The payment status for {order.public_ref} is {payment.status}.", payment=payment,
        ), settled

    item_id = call.item_id or (memory.pending_item if same_pending else None) or settled.last_item
    quantity = call.quantity or (memory.pending_quantity if same_pending else None)
    items = select(OrderItem).where(OrderItem.order_id == order.id)
    if item_id is None:
        candidates = db.scalars(items.order_by(OrderItem.id).limit(2)).all()
        item = candidates[0] if len(candidates) == 1 else None
    else:
        item = db.scalar(items.where(OrderItem.id == item_id))
    if item is None or quantity is None:
        if item is None:
            choices = ", ".join(str(row.id) for row in db.scalars(items.order_by(OrderItem.id).limit(10)))
            message = (
                f"Which item should I check? This order has item IDs {choices}."
                if choices else "This order has no recorded items to check."
            )
        else:
            message = "How many units should I check?"
        return Answer(status="clarification", intent=call.intent, message=message), Memory(
            last_order=order.public_ref, pending=call.intent, pending_order=order.public_ref,
            pending_item=item.id if item is not None else None, pending_quantity=quantity,
        )

    decision, ticket_id = eligibility.assess_for_conversation(
        db, order, item, quantity, customer=customer, conversation_id=conversation, now=now,
    )
    result = EligibilityView(
        status=decision.status, reason=decision.reason, policy_version=POLICY_VERSION,
        estimated_refund_minor=decision.amount_minor, currency=order.currency, ticket_id=ticket_id,
    )
    messages = {
        "eligible": "The requested units are eligible. The estimate is shown below.",
        "ineligible": "The requested units are ineligible under the current policy.",
        "needs_review": "This eligibility check needs human review. A case is available for this conversation.",
    }
    return Answer(status="answered", intent=call.intent, message=messages[result.status], eligibility=result), Memory(
        last_order=order.public_ref, last_item=item.id,
    )
