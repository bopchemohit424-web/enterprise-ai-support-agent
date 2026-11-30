import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from app.rag.search import PolicySearch

CASES_PATH = Path(__file__).resolve().parents[2] / "evaluations" / "policy_questions.json"


def evaluate(index: PolicySearch) -> dict:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    summary = defaultdict(lambda: {"passed": 0, "total": 0})
    failures = []
    for case in cases:
        effective_date = date.fromisoformat(case.get("as_of", "2026-11-30"))
        result = index.search(case["question"], as_of=effective_date, policy_id=case.get("policy_id"))
        citations = [item.citation.chunk_id.rsplit(":", 1)[0] for item in result.evidence]
        expected = case["expected"]
        passed = result.status == "insufficient_evidence" if expected is None else expected in citations
        counts = summary[case["category"]]
        counts["total"] += 1
        counts["passed"] += int(passed)
        if not passed:
            failures.append({
                "question": case["question"], "expected": expected,
                "retrieved": citations, "similarities": [item.similarity for item in result.evidence],
            })
    return {"categories": dict(summary), "failures": failures}
