from uuid import uuid4

import pytest

from test_phase1 import API, RIVER, client, demo, headers_for


def test_frontend_document_and_same_origin_assets(client):
    document = client.get("/")
    assert document.status_code == 200
    assert document.headers["cache-control"] == "no-store"
    assert "connect-src 'self'" in document.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in document.headers["content-security-policy"]
    assert "/ui/app.mjs" in document.text
    assert client.get("/ui/index.html").status_code == 404
    module = client.get("/ui/app.mjs")
    assert module.status_code == 200
    assert "javascript" in module.headers["content-type"]
    assert "GROQ_API_KEY" not in module.text


def test_sign_out_revokes_only_current_session(client, demo):
    signed_out = headers_for(client, demo)
    other = headers_for(client, demo)
    assert client.delete(f"{API}/auth/session").status_code == 401
    assert client.delete(f"{API}/auth/session", headers=signed_out).status_code == 204
    assert client.get(f"{API}/conversations", headers=signed_out).status_code == 401
    assert client.get(f"{API}/conversations", headers=other).status_code == 200


def test_structured_history_paginates_and_reflects_applied_cancellation(client, demo, monkeypatch):
    pytest.importorskip("langgraph")
    monkeypatch.setenv("SUPPORT_LLM_PROVIDER", "fake")
    from test_chat import answer, ask, start
    from test_chat_security import confirm

    customer = headers_for(client, demo)
    other = headers_for(client, demo, RIVER)
    path = start(client, customer)
    assert answer(ask(client, path, customer, "Track DEMO-1001"))["tracking"]["status"] == "delivered"
    key = uuid4()
    preview = answer(ask(client, path, customer, "Cancel DEMO-1002", key))["cancellation_preview"]
    assert client.get(f"{path}/turns", headers=other).status_code == 404
    assert client.get(f"{path}/turns").status_code == 401
    first = client.get(f"{path}/turns?limit=1", headers=customer)
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["turns"][0]["turn"]["answer"]["tracking"]["status"] == "delivered"
    assert confirm(client, path, customer, preview["id"]).status_code == 200
    second = client.get(f"{path}/turns?after={first.json()['next_cursor']}&limit=1", headers=customer).json()
    assert second["next_cursor"] is None
    assert second["turns"][0]["turn"]["answer"]["cancellation_preview"]["applied_at"]
    assert answer(ask(client, path, customer, "Cancel DEMO-1002", key))["cancellation_preview"]["applied_at"] is None
