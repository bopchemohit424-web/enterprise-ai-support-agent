from dataclasses import dataclass
from typing import Literal

POLICY_VERSION = "returns-v1"
WINDOW_SECONDS = 30 * 24 * 60 * 60


@dataclass(frozen=True)
class Decision:
    status: Literal["eligible", "ineligible", "needs_review"]
    reason: str
    amount_minor: int | None = None


def allocated_amount(paid_minor: int, total_units: int, units: int) -> int:
    """Allocate integer minor units cumulatively so partial amounts sum exactly."""
    return paid_minor * units // total_units


def check_window(now: int, delivered_at: int) -> Decision | None:
    if delivered_at > now:
        return Decision("needs_review", "delivery_timestamp_conflict")
    if now - delivered_at > WINDOW_SECONDS:
        return Decision("ineligible", "return_window_closed")


def evaluate(
    *, requested: int, purchased: int, item_paid: int,
    previous_units: int, captured: int, refunded: int,
) -> Decision:
    if requested > purchased - previous_units:
        return Decision("ineligible", "quantity_exceeds_remaining")

    estimate = (
        allocated_amount(item_paid, purchased, previous_units + requested)
        - allocated_amount(item_paid, purchased, previous_units)
    )
    if estimate > captured - refunded:
        return Decision("needs_review", "insufficient_refundable_balance")
    return Decision("eligible", "within_policy", estimate)
