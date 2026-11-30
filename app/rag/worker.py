"""Run policy retrieval over private stdin/stdout pipes."""

import json
import os
import sys
from dataclasses import asdict

from pydantic import ValidationError

from app.rag.protocol import (
    REQUEST, FrameError, Ready, SearchResponse, SearchResult, Shutdown, Stopped,
    WorkerError, decode_frame, encode_frame, read_frame,
)


def create_search():
    from app.rag.embeddings import load_embedder
    from app.rag.search import PolicySearch
    from app.rag.settings import runtime_root

    root = runtime_root()
    embedder = load_embedder(root)
    return PolicySearch(root, embedder), embedder.backend


def blocked_by_windows(error: Exception) -> bool:
    return any(
        getattr(candidate, "winerror", None) in (4551, 577)
        or "application control policy has blocked" in str(candidate).casefold()
        for candidate in (error, error.__cause__)
        if isinstance(candidate, (ImportError, OSError))
    )


def serve(source, sink, load=create_search) -> int:
    def send(message):
        sink.write(encode_frame(message))
        sink.flush()

    try:
        index, backend = load()
    except Exception as error:
        if blocked_by_windows(error):
            print("Windows code integrity blocked a retrieval dependency. Worker stopped.", file=sys.stderr)
            send(WorkerError(code="dependency_blocked"))
        else:
            print("RAG worker could not load the model or active index.", file=sys.stderr)
            send(WorkerError(code="startup_failed"))
        return 1
    send(Ready(backend=backend, pid=os.getpid()))

    while True:
        try:
            frame = read_frame(source)
        except EOFError:
            return 0
        except FrameError:
            send(WorkerError(code="invalid_request"))
            return 1

        try:
            request = decode_frame(frame, REQUEST)
        except (ValidationError, FrameError):
            send(WorkerError(code="invalid_request"))
            continue
        if isinstance(request, Shutdown):
            send(Stopped())
            return 0

        try:
            query = request.query
            result = index.search(
                query.question, as_of=query.as_of, policy_id=query.policy_id, limit=query.limit,
            )
        except ValueError:
            send(WorkerError(id=request.id, code="invalid_query"))
            continue
        except Exception as error:
            print("RAG search failed.", file=sys.stderr)
            code = "dependency_blocked" if blocked_by_windows(error) else "search_failed"
            send(WorkerError(id=request.id, code=code))
            return 1

        try:
            payload = SearchResult.model_validate_json(json.dumps(asdict(result)))
            send(SearchResponse(id=request.id, result=payload))
        except (ValidationError, FrameError):
            send(WorkerError(id=request.id, code="search_failed"))
            return 1


def main() -> None:
    # Reserve the original stdout pipe for frames. Library and native chatter goes to stderr.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        raise SystemExit(serve(sys.stdin.buffer, protocol))


if __name__ == "__main__":
    main()
