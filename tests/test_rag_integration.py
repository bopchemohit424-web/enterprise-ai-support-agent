import sys
from datetime import date
from importlib.util import find_spec

import pytest

from app.rag.embeddings import load_embedder
from app.rag.evaluation import evaluate
from app.rag.search import PolicySearch, ingest
from app.rag.settings import (
    MODEL_FILES, ONNX_FILES, POLICY_DIR, backend_root, model_path, runtime_root, selected_backend,
)


@pytest.fixture(scope="module")
def indexed(tmp_path_factory):
    backend = selected_backend()
    dependency = "onnxruntime" if backend == "onnx" else "sentence_transformers"
    if find_spec("chromadb") is None or find_spec(dependency) is None:
        pytest.skip("Run this test in the separate retrieval environment")
    model_root = runtime_root()
    model_files = ONNX_FILES if backend == "onnx" else MODEL_FILES
    path = model_path(backend_root(model_root, backend))
    if not all((path / name).is_file() for name in model_files):
        pytest.skip("Download the pinned embedding model before running integration tests")

    model = load_embedder(model_root)
    root = tmp_path_factory.mktemp("policy_index")
    first = ingest(root, POLICY_DIR, model)
    assert first == ingest(root, POLICY_DIR, model)
    assert first[1] == 12
    if backend == "onnx":
        assert (root / "onnx" / "active-index").is_file()
        assert not (root / "active-index").exists()
        assert "torch" not in sys.modules
    return PolicySearch(root, model)


def test_real_retrieval_benchmark(indexed):
    report = evaluate(indexed)
    assert not report["failures"], report
    assert sum(row["total"] for row in report["categories"].values()) == 17
    if indexed.embedder.backend == "onnx":
        assert "torch" not in sys.modules


def test_filtered_citations_are_verbatim_and_exclude_archive(indexed):
    current = indexed.search(
        "What is the return window after delivery?", policy_id="returns", as_of=date(2025, 1, 1),
    )
    assert current.evidence
    assert {item.citation.version for item in current.evidence} == {"returns-v1"}
    first = current.evidence[0]
    assert first.excerpt in (POLICY_DIR / first.citation.source).read_text(encoding="utf-8")
    historical = indexed.search(
        "What was the 60-day return window after delivery?",
        policy_id="returns", as_of=date(2024, 12, 31),
    )
    assert {item.citation.version for item in historical.evidence} == {"returns-2024"}
    assert indexed.search("Can I return my order?", policy_id="unknown").status == "insufficient_evidence"
