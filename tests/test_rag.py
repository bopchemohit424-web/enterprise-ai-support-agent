import json
import re
from datetime import date

import pytest

from app.domain.returns import POLICY_VERSION, WINDOW_SECONDS
from app.rag import search
from app.rag.corpus import build_chunks, read_corpus, token_windows
from app.rag.settings import MODEL_REVISION, POLICY_DIR, runtime_root
from app.services.cancellation import CONFIRMATION_SECONDS


class WordTokenizer:
    max_tokens = 120

    def offsets(self, text):
        return [match.span() for match in re.finditer(r"\S+", text)]

    def count(self, text):
        return len(self.offsets(text)) + 2


def test_token_windows_keep_verbatim_text_and_overlap():
    text = " ".join(f"term{number}" for number in range(50))
    tokenizer = WordTokenizer()
    windows = list(token_windows(text, "Test policy. ", tokenizer, 12, 3))
    assert all(window in text and tokenizer.count("Test policy. " + window) <= 12 for window in windows)
    assert windows[0].split()[-3:] == windows[1].split()[:3]
    assert windows[-1].endswith("term49")


def test_policy_sections_match_business_constants():
    documents = {source.policy.version: source.policy for source in read_corpus(POLICY_DIR)}
    window = documents[POLICY_VERSION].sections[0]
    assert f"{WINDOW_SECONDS // 86400} days" in window.text
    assert "inclusive" in window.text
    confirmation = next(
        section for section in documents["cancellations-v1"].sections if section.id == "confirmation"
    )
    assert f"{CONFIRMATION_SECONDS // 60} minutes" in confirmation.text
    chunks = build_chunks(read_corpus(POLICY_DIR), WordTokenizer(), 120, 20)
    assert len(chunks) == len({chunk.id for chunk in chunks}) == 12
    assert all((POLICY_DIR / chunk.metadata["source"]).is_file() for chunk in chunks)


def test_rejects_overlapping_policy_versions(tmp_path):
    policy = json.loads((POLICY_DIR / "returns-v1.json").read_text())
    (tmp_path / "first.json").write_text(json.dumps(policy))
    policy["version"] = "returns-v2"
    (tmp_path / "second.json").write_text(json.dumps(policy))
    with pytest.raises(ValueError, match="overlapping"):
        read_corpus(tmp_path)


def test_synced_runtime_path_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORT_RAG_DIR", str(tmp_path / "OneDrive - Demo" / "rag"))
    with pytest.raises(ValueError, match="outside OneDrive"):
        runtime_root()


class RuntimeFake(WordTokenizer):
    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def test_retrieval_filters_before_scoring_and_abstains(tmp_path, monkeypatch):
    chunks = build_chunks(read_corpus(POLICY_DIR), WordTokenizer(), 120, 20)
    active = next(chunk for chunk in chunks if chunk.id == "returns:returns-v1:return-window:1")

    class Collection:
        metadata = {"format": search.INDEX_FORMAT, "model_revision": MODEL_REVISION}

        def query(self, **kwargs):
            assert kwargs["where"] == {"$and": [
                {"effective_from": {"$lte": date(2025, 1, 1).toordinal()}},
                {"effective_until": {"$gt": date(2025, 1, 1).toordinal()}},
                {"policy_id": {"$eq": "returns"}},
            ]}
            return {
                "documents": [[active.text, active.text]],
                "metadatas": [[active.metadata, active.metadata]],
                "distances": [[self.distance, self.distance]],
            }

    collection = Collection()
    collection.distance = 0.1
    (tmp_path / "active-index").write_text("policy-test")
    monkeypatch.setattr(search, "open_chroma", lambda root: type(
        "Client", (), {"get_collection": lambda self, *args, **kwargs: collection}
    )())
    index = search.PolicySearch(tmp_path, RuntimeFake())
    params = {"as_of": date(2025, 1, 1), "policy_id": "returns"}
    results = index.search("What is the return window?", **params).evidence
    assert len(results) == 1
    evidence = results[0]
    assert evidence.similarity == 0.9
    assert evidence.citation.version == "returns-v1"
    assert evidence.citation.source == "returns-v1.json"
    assert evidence.excerpt == active.text
    collection.distance = 0.99
    assert index.search("What is the weather?", **params).status == "insufficient_evidence"
    with pytest.raises(ValueError, match="token limit"):
        index.search("word " * 130)
    with pytest.raises(ValueError, match="Limit"):
        index.search("test", limit=0)
