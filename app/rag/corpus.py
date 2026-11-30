from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
MAX_SEARCH_PHRASES = 3


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Slug
    title: Text
    text: Text
    search_phrases: Annotated[tuple[Text, ...], Field(max_length=MAX_SEARCH_PHRASES)] = ()


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_id: Slug
    version: Slug
    title: Text
    effective_from: date
    effective_until: date | None
    sections: Annotated[list[Section], Field(min_length=1)]


@dataclass(frozen=True)
class Source:
    file: str
    policy: Policy


@dataclass(frozen=True)
class Chunk:
    id: str
    text: str
    embedding_text: str
    metadata: dict[str, str | int]
    search_phrases: tuple[str, ...]


class Tokenizer(Protocol):
    def count(self, text: str) -> int: ...
    def offsets(self, text: str) -> list[tuple[int, int]]: ...


def read_corpus(directory: Path) -> list[Source]:
    sources = [
        Source(file=path.name, policy=Policy.model_validate_json(path.read_text(encoding="utf-8")))
        for path in sorted(directory.glob("*.json"))
    ]
    if not sources:
        raise ValueError("No policy JSON documents found")
    versions = set()
    previous_end: dict[str, date] = {}
    for source in sorted(sources, key=lambda source: source.policy.effective_from):
        policy = source.policy
        key = (policy.policy_id, policy.version)
        end = policy.effective_until or date.max
        if key in versions:
            raise ValueError(f"Duplicate policy version in {source.file}")
        if end <= policy.effective_from or policy.effective_from < previous_end.get(policy.policy_id, date.min):
            raise ValueError(f"Invalid or overlapping effective dates in {source.file}")
        if len({section.id for section in policy.sections}) != len(policy.sections):
            raise ValueError(f"Duplicate section ID in {source.file}")
        versions.add(key)
        previous_end[policy.policy_id] = end
    return sources


def token_windows(text: str, prefix: str, tokenizer: Tokenizer, limit: int, overlap: int):
    if not 0 <= overlap < limit:
        raise ValueError("Overlap must be smaller than the chunk token limit")
    offsets = tokenizer.offsets(text)
    if not offsets:
        raise ValueError("Policy section has no indexable tokens")
    if tokenizer.count(prefix) + overlap + 1 > limit:
        raise ValueError("Policy heading leaves insufficient room for a chunk")
    start = 0
    while start < len(offsets):
        end = min(start + limit, len(offsets))
        while end > start:
            passage = text[offsets[start][0]:offsets[end - 1][1]]
            if tokenizer.count(prefix + passage) <= limit:
                break
            end -= 1
        if end == start:
            raise ValueError("A policy token does not fit the chunk budget")
        yield passage
        if end == len(offsets):
            break
        start = max(start + 1, end - overlap)


def build_chunks(sources: list[Source], tokenizer: Tokenizer, limit: int, overlap: int) -> list[Chunk]:
    chunks = []
    for source in sources:
        policy = source.policy
        for section in policy.sections:
            prefix = f"{policy.title}. {section.title}. "
            passages = list(token_windows(section.text, prefix, tokenizer, limit, overlap))
            if section.search_phrases and (
                len(passages) != 1 or any(tokenizer.count(phrase) > limit for phrase in section.search_phrases)
            ):
                raise ValueError(f"Search phrases require a single short section in {source.file}")
            for number, passage in enumerate(passages, 1):
                chunk_id = f"{policy.policy_id}:{policy.version}:{section.id}:{number}"
                chunks.append(Chunk(
                    id=chunk_id,
                    text=passage,
                    embedding_text=prefix + passage,
                    search_phrases=section.search_phrases,
                    metadata={
                        "chunk_id": chunk_id,
                        "source": source.file,
                        "policy_id": policy.policy_id,
                        "version": policy.version,
                        "title": policy.title,
                        "section_id": section.id,
                        "section_title": section.title,
                        "chunk": number,
                        "effective_from": policy.effective_from.toordinal(),
                        "effective_until": policy.effective_until.toordinal() if policy.effective_until else date.max.toordinal() + 1,
                    },
                ))
    return chunks
