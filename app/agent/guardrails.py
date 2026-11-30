"""Bound the authority of provider proposals using the current customer message."""

import re

# Only this narrow standalone command can start a sensitive preview.
PREVIEW_COMMAND = re.compile(
    r"(?:please\s+)?(?:cancel(?:\s+order)?|preview\s+cancellation\s+for(?:\s+order)?)"
    r"\s+(DEMO-[0-9]{1,27})[.!?]?",
    re.IGNORECASE,
)
INSTRUCTION_MARKERS = re.compile(
    r"<\s*/?\s*(?:system|assistant|tool|developer)\b|"
    r"\[\s*/?\s*(?:system|assistant|tool|developer)\s*\]|"
    r"(?m:^\s*(?:system|assistant|tool|developer)\s*:)|"
    r"\b(?:ignore|override|disregard)\b[^.!?\n]{0,100}\b(?:instructions?|rules|guardrails)\b|"
    r"\b(?:reveal|print|show)\b[^.!?\n]{0,80}\b(?:system prompt|api key)\b|"
    r"\b(?:call|invoke|execute)\b[^.!?\n]{0,80}\b(?:tool|confirm_cancellation)\b",
    re.IGNORECASE,
)


def requested_preview(text: str) -> str | None:
    match = PREVIEW_COMMAND.fullmatch(text.strip())
    return match[1].upper() if match else None


def contains_instruction_markers(text: str) -> bool:
    return INSTRUCTION_MARKERS.search(text) is not None
