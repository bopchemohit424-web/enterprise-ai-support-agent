import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from app.rag.corpus import MAX_SEARCH_PHRASES, build_chunks, read_corpus
from app.rag.embeddings import Embedder
from app.rag.settings import (
    BATCH_SIZE, CHUNK_TOKENS, MODEL_ID, MODEL_REVISION, OVERLAP_TOKENS, backend_root, vector_path,
)

MIN_SIMILARITY = 0.43
INDEX_FORMAT = 3


@dataclass(frozen=True)
class Citation:
    chunk_id: str
    policy_id: str
    source: str
    title: str
    version: str
    section_id: str
    section_title: str
    chunk: int
    effective_from: str
    effective_until: str | None


@dataclass(frozen=True)
class Evidence:
    excerpt: str
    similarity: float
    citation: Citation


@dataclass(frozen=True)
class Result:
    status: Literal["evidence_found", "insufficient_evidence"]
    as_of: str
    evidence: list[Evidence]


def open_chroma(root: Path):
    import chromadb
    from chromadb.config import Settings

    return chromadb.PersistentClient(
        path=str(vector_path(root)),
        settings=Settings(anonymized_telemetry=False, chroma_otel_granularity="none"),
    )


def activate(root: Path, name: str) -> None:
    # Keep the old collection active until all batches were written successfully.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as file:
        temporary = Path(file.name)
        file.write(name)
    try:
        temporary.replace(root / "active-index")
    finally:
        temporary.unlink(missing_ok=True)


def ingest(root: Path, directory: Path, embedder: Embedder) -> tuple[str, int]:
    chunks = build_chunks(
        read_corpus(directory), embedder, min(CHUNK_TOKENS, embedder.max_tokens), OVERLAP_TOKENS,
    )
    # The collection name changes whenever the embedding recipe or source content changes.
    payload = {
        "format": INDEX_FORMAT, "model": MODEL_ID, "revision": MODEL_REVISION,
        "chunks": [
            (chunk.id, chunk.embedding_text, chunk.search_phrases, chunk.metadata) for chunk in chunks
        ],
    }
    metadata = {"format": INDEX_FORMAT, "model_revision": MODEL_REVISION}
    if getattr(embedder, "backend", None) == "onnx":
        root = backend_root(root, "onnx")
        metadata["embedding_backend"] = "onnx"
        payload["embedding_backend"] = "onnx"
    fingerprint = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    name = f"policy-{fingerprint[:48]}"
    root.mkdir(parents=True, exist_ok=True)
    collection = open_chroma(root).get_or_create_collection(
        name, embedding_function=None, configuration={"hnsw": {"space": "cosine", "num_threads": 2}},
        metadata=metadata,
    )
    entries = [
        (chunk, f"{chunk.id}:match-{number}", embedding_text)
        for chunk in chunks
        for number, embedding_text in enumerate((chunk.embedding_text, *chunk.search_phrases))
    ]
    if collection.count() != len(entries):
        for start in range(0, len(entries), BATCH_SIZE):
            batch = entries[start:start + BATCH_SIZE]
            collection.upsert(
                ids=[entry_id for _, entry_id, _ in batch],
                documents=[chunk.text for chunk, _, _ in batch],
                metadatas=[chunk.metadata for chunk, _, _ in batch],
                embeddings=embedder.embed([embedding_text for _, _, embedding_text in batch]),
            )
    if collection.count() != len(entries):
        raise RuntimeError("The policy index is incomplete")
    activate(root, name)
    return name, len(chunks)


def cite(metadata: dict) -> Citation:
    end = metadata["effective_until"]
    return Citation(
        chunk_id=metadata["chunk_id"], policy_id=metadata["policy_id"], source=metadata["source"],
        title=metadata["title"], version=metadata["version"], section_id=metadata["section_id"],
        section_title=metadata["section_title"], chunk=metadata["chunk"],
        effective_from=date.fromordinal(metadata["effective_from"]).isoformat(),
        effective_until=date.fromordinal(end).isoformat() if end <= date.max.toordinal() else None,
    )


class PolicySearch:
    def __init__(self, root: Path, embedder: Embedder):
        onnx = getattr(embedder, "backend", None) == "onnx"
        root = backend_root(root, "onnx") if onnx else root
        active = root / "active-index"
        if not active.is_file():
            raise FileNotFoundError("No policy index is active. Run the ingest command first.")
        self.embedder = embedder
        self.collection = open_chroma(root).get_collection(active.read_text(encoding="utf-8"), embedding_function=None)
        metadata = self.collection.metadata or {}
        if metadata.get("format") != INDEX_FORMAT or metadata.get("model_revision") != MODEL_REVISION:
            raise ValueError("The active policy index uses a different format or model. Run ingest again.")
        if metadata.get("embedding_backend") != ("onnx" if onnx else None):
            raise ValueError("The active policy index uses a different embedding backend. Run ingest again.")

    def search(
        self, question: str, *, as_of: date | None = None, policy_id: str | None = None,
        limit: int = 3,
    ) -> Result:
        question = question.strip()
        if not question or len(question) > 1000 or self.embedder.count(question) > self.embedder.max_tokens:
            raise ValueError("Enter a nonempty question within the model's token limit (at most 1000 characters)")
        if not 1 <= limit <= 5:
            raise ValueError("Limit must be between 1 and 5")

        effective_on = as_of or datetime.now(UTC).date()
        day = effective_on.toordinal()
        constraints = [{"effective_from": {"$lte": day}}, {"effective_until": {"$gt": day}}]
        if policy_id is not None:
            constraints.append({"policy_id": {"$eq": policy_id}})
        result = self.collection.query(
            query_embeddings=self.embedder.embed([question]),
            n_results=limit * (1 + MAX_SEARCH_PHRASES),
            where={"$and": constraints}, include=["documents", "metadatas", "distances"],
        )
        evidence = []
        cited_chunks = set()
        for excerpt, metadata, distance in zip(
            result["documents"][0], result["metadatas"][0], result["distances"][0], strict=True,
        ):
            if not isfinite(distance):
                continue
            similarity = max(-1.0, min(1.0, 1.0 - distance))
            chunk_id = metadata["chunk_id"]
            if similarity >= MIN_SIMILARITY and chunk_id not in cited_chunks:
                evidence.append(Evidence(excerpt, round(similarity, 4), cite(metadata)))
                cited_chunks.add(chunk_id)
                if len(evidence) == limit:
                    break
        return Result(
            status="evidence_found" if evidence else "insufficient_evidence",
            as_of=effective_on.isoformat(), evidence=evidence,
        )
