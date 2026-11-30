"""Exercise the production worker bridge from the API interpreter."""

import argparse
import json
from datetime import date

from app.agent.rag_client import InvalidRagQuery, RagUnavailable, RagWorkerClient
from app.rag.evaluation import evaluate
from app.rag.protocol import Query


class BenchmarkAdapter:
    def __init__(self, client: RagWorkerClient):
        self.client = client

    def search(self, question: str, **options):
        return self.client.search(Query(question=question, **options))


def main():
    parser = argparse.ArgumentParser(description="Verify the local API-to-RAG worker bridge")
    parser.add_argument("question", nargs="?")
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--policy-id")
    parser.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    if not args.benchmark and args.question is None:
        parser.error("Provide a question or --benchmark")
    try:
        with RagWorkerClient.from_settings() as client:
            if not client.wait_ready(65):
                raise RagUnavailable("RAG worker did not become ready; check the interpreter, model and active index")
            output = {"backend": client.backend}
            if args.benchmark:
                report = evaluate(BenchmarkAdapter(client))
                output["benchmark"] = report
                print(json.dumps(output, indent=2))
                if report["failures"]:
                    parser.exit(1)
            else:
                result = client.search(Query(
                    question=args.question, policy_id=args.policy_id, as_of=args.as_of,
                ))
                output["result"] = result.model_dump(mode="json")
                print(json.dumps(output, indent=2))
    except (RagUnavailable, InvalidRagQuery, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
