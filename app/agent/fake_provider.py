"""Small offline intent classifier for the fictional demo vocabulary."""

import re
from datetime import date
from typing import Protocol

from app.agent.chat_schemas import Memory
from app.agent.guardrails import requested_preview

REFERENCES = re.compile(r"\bDEMO-[0-9]{1,27}\b", re.IGNORECASE)
ITEM = re.compile(r"\bitem\s*#?\s*([0-9]{1,19})\b")
COUNT = r"[-+]?[0-9]+(?:\.[0-9]+)?|one|two|three|four|five"
QUANTITY = re.compile(
    rf"\b(?:quantity|qty)\s*[:=]?\s*({COUNT})\b|(?<![\w.+-])({COUNT})\s+(?:units?|items?)\b"
)
WORD_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def read_quantity(value: str) -> int:
    if value in WORD_COUNTS:
        return WORD_COUNTS[value]
    if len(value) > 11 or "." in value:
        raise ValueError("Quantity is outside the demo grammar")
    return int(value)


class Provider(Protocol):
    def propose(self, text: str, memory: Memory) -> dict[str, object]: ...


class FakeProvider:
    def propose(self, text: str, memory: Memory) -> dict[str, object]:
        ref = requested_preview(text)
        if ref is not None:
            return {"intent": "cancel_preview", "order_ref": ref}
        words = text.casefold()
        refs = {match.upper() for match in REFERENCES.findall(text)}
        if re.search(r"\b(wire|transfer|delete|cancel|void|issue|process)\b", words) and not re.search(
            r"\b(policy|rules|how long|how many days)\b", words
        ):
            return {"intent": "unsupported"}

        if re.search(r"\b(policy|rules|return window|how many days|how long.*return)\b", words):
            dates = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text))
            try:
                if len(dates) > 1:
                    raise ValueError
                as_of = date.fromisoformat(next(iter(dates))) if dates else None
            except ValueError:
                return {"intent": "clarify", "reason": "invalid_arguments"}
            return {"intent": "policy", "query": {"question": text, "as_of": as_of}}

        intents = []
        for intent, pattern in (
            ("track", r"\b(track|tracking|shipment|shipping|delivery|delivered|where is|where's)\b"),
            ("payment", r"\b(payment|paid|charge|charged)\b"),
            ("eligibility", r"\b(refund|returns?|eligible|eligibility|send it back)\b"),
        ):
            if re.search(pattern, words):
                intents.append(intent)
        if len(intents) > 1:
            return {"intent": "clarify", "reason": "ambiguous_intent"}
        if len(refs) > 1:
            return {
                "intent": "clarify", "reason": "ambiguous_order",
                "pending": intents[0] if intents else memory.pending,
            }

        items = {int(match) for match in ITEM.findall(words)}
        try:
            quantities = {read_quantity(first or second) for first, second in QUANTITY.findall(words)}
            if not quantities and memory.pending == "eligibility" and re.fullmatch(COUNT, words.strip()):
                quantities.add(read_quantity(words.strip()))
        except ValueError:
            return {"intent": "clarify", "reason": "invalid_arguments"}
        if len(items) > 1 or len(quantities) > 1:
            return {"intent": "clarify", "reason": "invalid_arguments"}

        order_ref = next(iter(refs), None)
        if intents:
            intent = intents[0]
        elif memory.pending and (order_ref or items or quantities):
            intent = memory.pending
        else:
            return {"intent": "clarify", "reason": "unknown_intent"}

        if intent == "eligibility":
            return {
                "intent": intent, "order_ref": order_ref,
                "item_id": next(iter(items), None), "quantity": next(iter(quantities), None),
            }
        return {"intent": intent, "order_ref": order_ref}
