import argparse
import json
from dataclasses import asdict
from datetime import date

from app.rag.embeddings import download_model, load_embedder
from app.rag.evaluation import evaluate
from app.rag.search import PolicySearch, ingest
from app.rag.settings import POLICY_DIR, runtime_root


def main() -> None:
    parser = argparse.ArgumentParser(description="Retrieve evidence from fictional local support policies")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("download-model", help="Download the pinned CPU embedding model once")
    commands.add_parser("ingest", help="Index the checked-in policy documents")
    commands.add_parser("evaluate", help="Run the labeled retrieval benchmark")
    search = commands.add_parser("search", help="Search indexed policy text")
    search.add_argument("question")
    search.add_argument("--as-of", type=date.fromisoformat, help="Policy effective date, YYYY-MM-DD (default: today in UTC)")
    search.add_argument("--policy-id", help="Restrict results to one policy family")
    search.add_argument("--limit", type=int, default=3)

    args = parser.parse_args()
    try:
        root = runtime_root()
        if args.command == "download-model":
            print(download_model(root))
            return
        embedder = load_embedder(root)
        if args.command == "ingest":
            collection, chunks = ingest(root, POLICY_DIR, embedder)
            print(json.dumps({"collection": collection, "chunks": chunks, "backend": embedder.backend}))
        elif args.command == "evaluate":
            report = evaluate(PolicySearch(root, embedder))
            print(json.dumps(report, indent=2))
            if report["failures"]:
                parser.exit(1)
        else:
            result = PolicySearch(root, embedder).search(
                args.question, as_of=args.as_of, policy_id=args.policy_id, limit=args.limit,
            )
            print(json.dumps(asdict(result), indent=2))
    except (ValueError, FileNotFoundError, RuntimeError, ImportError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
