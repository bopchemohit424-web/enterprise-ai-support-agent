"""Versioned JSON Lines shared by the API and the retrieval worker."""

import json
from datetime import date
from typing import Annotated, BinaryIO, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

VERSION = 1
MAX_FRAME = 64 * 1024
PolicyId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Envelope(WireModel):
    version: Literal[1] = VERSION


class Query(WireModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    as_of: date | None = None
    policy_id: PolicyId | None = None
    limit: Annotated[int, Field(ge=1, le=5)] = 3


class SearchRequest(Envelope):
    type: Literal["search"] = "search"
    id: UUID
    query: Query


class Shutdown(Envelope):
    type: Literal["shutdown"] = "shutdown"


class Ready(Envelope):
    type: Literal["ready"] = "ready"
    backend: Literal["sentence-transformers", "transformers", "onnx"]
    pid: Annotated[int, Field(gt=0)]


class Stopped(Envelope):
    type: Literal["stopped"] = "stopped"


class Citation(WireModel):
    chunk_id: str
    policy_id: PolicyId
    source: str
    title: str
    version: str
    section_id: str
    section_title: str
    chunk: Annotated[int, Field(ge=1)]
    effective_from: date
    effective_until: date | None


class Evidence(WireModel):
    excerpt: str
    similarity: Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]
    citation: Citation


class SearchResult(WireModel):
    status: Literal["evidence_found", "insufficient_evidence"]
    as_of: date
    evidence: Annotated[list[Evidence], Field(max_length=5)]

    @model_validator(mode="after")
    def evidence_matches_status(self):
        if bool(self.evidence) != (self.status == "evidence_found"):
            raise ValueError("Evidence does not match status")
        return self


class SearchResponse(Envelope):
    type: Literal["result"] = "result"
    id: UUID
    result: SearchResult


class WorkerError(Envelope):
    type: Literal["error"] = "error"
    id: UUID | None = None
    code: Literal["invalid_request", "invalid_query", "startup_failed", "search_failed", "dependency_blocked"]


REQUEST = TypeAdapter(Annotated[SearchRequest | Shutdown, Field(discriminator="type")])
RESPONSE = TypeAdapter(Annotated[Ready | Stopped | SearchResponse | WorkerError, Field(discriminator="type")])


class FrameError(ValueError):
    pass


def read_frame(stream: BinaryIO) -> bytes:
    line = stream.readline(MAX_FRAME + 1)
    if not line:
        raise EOFError("Worker pipe closed")
    if len(line) > MAX_FRAME or not line.endswith(b"\n"):
        raise FrameError("Frame is too large or incomplete")
    return line


def encode_frame(message: Envelope) -> bytes:
    frame = message.model_dump_json().encode("utf-8") + b"\n"
    if len(frame) > MAX_FRAME:
        raise FrameError("Frame is too large")
    return frame


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FrameError("Duplicate JSON key")
        result[key] = value
    return result


def decode_frame(frame: bytes, adapter: TypeAdapter):
    try:
        envelope = json.loads(frame.decode("utf-8"), object_pairs_hook=reject_duplicate_keys)
    except (ValueError, RecursionError) as error:
        raise FrameError("Invalid JSON frame") from error
    if not isinstance(envelope, dict) or type(envelope.get("version")) is not int:
        raise FrameError("Missing or invalid protocol version")
    return adapter.validate_json(frame)
