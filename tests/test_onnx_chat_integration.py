"""Opt-in verification of the real ONNX worker through authenticated chat."""

import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.agent.rag_probe import BenchmarkAdapter
from app.main import app
from app.rag.evaluation import evaluate
from test_groq_provider import completion, use_mock
from test_phase1 import API, demo, headers_for


@pytest.mark.skipif(
    os.environ.get("SUPPORT_ONNX_CHAT_TEST") != "1",
    reason="Requires the provisioned ONNX model and persistent index",
)
def test_real_onnx_worker_benchmark_and_authenticated_chat(demo, monkeypatch):
    pytest.importorskip("langgraph")
    monkeypatch.delenv("SUPPORT_RAG_BACKEND", raising=False)
    monkeypatch.setenv("SUPPORT_RAG_WORKER", "1")
    with TestClient(app) as api:
        worker = app.state.rag_worker
        assert worker.wait_ready(65)
        assert worker.backend == "onnx"
        pid = worker.pid
        report = evaluate(BenchmarkAdapter(worker))
        assert not report["failures"], report
        assert sum(category["passed"] for category in report["categories"].values()) == 17

        headers = headers_for(api, demo)
        conversation = api.post(f"{API}/conversations", headers=headers)
        assert conversation.status_code == 201
        turns = f"{API}/conversations/{conversation.json()['id']}/turns"

        def body(question):
            return {"request_id": str(uuid4()), "text": question}

        def ask(question):
            response = api.post(turns, headers=headers, json=body(question))
            assert response.status_code == 200, response.text
            return response.json()["answer"]

        assert api.post(turns, json=body("What is the return policy?")).status_code == 401
        current = ask("What is the 30-day return window after delivery?")
        assert current["policy"]["evidence"][0]["citation"]["version"] == "returns-v1"
        history = ask("What was the 60-day return window after delivery on 2024-12-31?")
        assert history["policy"]["evidence"][0]["citation"]["version"] == "returns-2024"
        irrelevant = ask("What is the weather policy for tomorrow?")
        assert irrelevant["status"] == "insufficient_evidence" and irrelevant["policy"]["evidence"] == []
        calls = use_mock(monkeypatch,
            completion("route_turn", {"intent": "policy"}),
            completion("select_evidence", {"ids": ["c1"]}),
        )
        grounded = ask("What is the 30-day return window after delivery?")
        assert grounded["policy"]["evidence"][0]["citation"]["version"] == "returns-v1"
        assert len(grounded["policy"]["evidence"]) == 1 and len(calls) == 2
        assert worker.pid == pid
    assert worker.pid is None and not worker.thread.is_alive()
