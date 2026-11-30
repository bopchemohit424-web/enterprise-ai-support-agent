"""Run the three fictional Groq smoke turns and print only allowlisted diagnostics."""
import argparse
import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MODEL = "openai/gpt-oss-20b"
QUESTIONS = (
    ("Has DEMO-1001 shipped?", "track", ["route_turn"]),
    ("Did the payment go through?", "payment", ["route_turn"]),
    ("What is the 30-day return window after delivery?", "policy", ["route_turn", "select_evidence"]),
)
RATE_HEADERS = (
    "x-ratelimit-limit-requests", "x-ratelimit-limit-tokens",
    "x-ratelimit-remaining-requests", "x-ratelimit-remaining-tokens", "retry-after",
)


class CheckFailed(Exception):
    pass


def check(condition, reason):
    if not condition:
        raise CheckFailed(reason)


def verify(answer, intent):
    check((answer["status"], answer["intent"]) == ("answered", intent), "unexpected_intent_or_answer")
    if intent == "track":
        row = answer["tracking"] or {}
        check((row.get("order_ref"), row.get("status")) == ("DEMO-1001", "delivered"), "tracking_accuracy")
        return {"order_ref": "DEMO-1001", "status": "delivered"}
    if intent == "payment":
        row = answer["payment"] or {}
        latest = row.get("latest_payment") or {}
        check((row.get("order_ref"), row.get("status"), latest.get("amount_minor"), latest.get("currency"))
              == ("DEMO-1001", "captured", 4299, "USD"), "payment_or_conversation_memory")
        return {"order_ref_from_memory": "DEMO-1001", "status": "captured", "amount_minor": 4299, "currency": "USD"}

    source = json.loads((ROOT / "policies" / "returns-v1.json").read_text(encoding="utf-8"))
    sections = {section["id"]: section["text"] for section in source["sections"]}
    relevant = False
    for result in (answer["policy"] or {}).get("evidence", []):
        cite, excerpt = result["citation"], result["excerpt"]
        check(cite["source"] == "returns-v1.json" and cite["version"] == "returns-v1"
              and excerpt and excerpt in sections.get(cite["section_id"], ""), "unverified_citation")
        relevant |= cite["section_id"] == "return-window" and "30 days" in excerpt
    check(relevant, "missing_relevant_30_day_citation")
    return {"backend": "onnx", "policy": "returns-v1", "section": "return-window", "days": 30}


def run(report, transport=None):
    sys.path.insert(0, str(ROOT))
    os.environ.update(SUPPORT_LLM_PROVIDER="groq", SUPPORT_GROQ_MODEL=MODEL,
                      SUPPORT_RAG_BACKEND="onnx", SUPPORT_RAG_WORKER="1",
                      HF_HUB_OFFLINE="1", DISABLE_SQLALCHEMY_CEXT_RUNTIME="1")
    import httpx
    from alembic import command
    from alembic.config import Config
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from app.agent.groq_provider import ProviderError, TemporaryProviderError
    from app.api import chat_routes
    from app.db import make_engine
    from app.main import app
    from app.seed import seed

    requests = report["requests"]
    original = chat_routes.configured_groq

    def before(request):
        check(len(requests) < 6 and str(request.url) == "https://api.groq.com/openai/v1/chat/completions",
              "provider_request_boundary")
        body = json.loads(request.content)
        name = body["tool_choice"]["function"]["name"]
        check(body["model"] == MODEL and name in {"route_turn", "select_evidence"}, "unexpected_model_or_tool")
        requests.append({"tool": name})

    def after(response):
        requests[-1]["http_status"] = response.status_code
        requests[-1]["limits"] = {
            key: response.headers[key] for key in RATE_HEADERS
            if key in response.headers and response.headers[key].isascii() and response.headers[key].isdigit()
        }

    @contextmanager
    def stop_on_error(*, reserve_call):
        http = httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                            event_hooks={"request": [before], "response": [after]})
        with original(http, reserve_call=reserve_call) as provider:
            send = provider.send

            def single_attempt(**kwargs):
                started, count = perf_counter(), len(requests)
                try:
                    return send(**kwargs)
                except TemporaryProviderError as error:
                    raise ProviderError(error.code, error.status, retry_after=error.retry_after) from None
                finally:
                    if len(requests) > count:
                        requests[-1]["latency_ms"] = round((perf_counter() - started) * 1000)

            provider.send = single_attempt
            yield provider

    with TemporaryDirectory(prefix="support-groq-smoke-") as folder:
        db = Path(folder) / "fictional.sqlite3"
        os.environ["SUPPORT_DB_PATH"] = str(db)
        command.upgrade(Config(ROOT / "alembic.ini"), "head")
        engine = make_engine(db)
        try:
            with Session(engine) as session:
                users = seed(session)
        finally:
            engine.dispose()

        chat_routes.configured_groq = stop_on_error
        try:
            with TestClient(app, raise_server_exceptions=False) as api:
                worker = app.state.rag_worker
                check(worker.wait_ready(65) and worker.backend == "onnx", "onnx_worker_not_ready")
                name = "nova@example.test"
                login = api.post("/api/v1/auth/token", json={"login": name, "password": users[name]})
                check(login.status_code == 200, "local_authentication_failed")
                auth = {"Authorization": "Bearer " + login.json()["access_token"]}
                conversation = api.post("/api/v1/conversations", headers=auth)
                check(conversation.status_code == 201, "local_conversation_failed")
                path = f"/api/v1/conversations/{conversation.json()['id']}/turns"
                for question, intent, tools in QUESTIONS:
                    started, count = perf_counter(), len(requests)
                    response = api.post(path, headers=auth, json={"text": question, "request_id": str(uuid4())})
                    row = {"expected_intent": intent, "http_status": response.status_code,
                           "latency_ms": round((perf_counter() - started) * 1000)}
                    report["turns"].append(row)
                    check(response.status_code == 200, "chat_or_provider_error")
                    check([item["tool"] for item in requests[count:]] == tools, "unexpected_tool_sequence")
                    row["verified"] = verify(response.json()["answer"], intent)
        finally:
            chat_routes.configured_groq = original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--free-plan-confirmed", action="store_true")
    args = parser.parse_args()
    if not args.free_plan_confirmed or not os.environ.get("GROQ_API_KEY", "").strip():
        parser.exit(2, "Confirm the Free plan in Groq Console and enter a key through the masked setup first.\n")
    logging.disable(logging.CRITICAL)
    report = {"model": MODEL, "plan_console_confirmed": True, "requests": [], "turns": []}
    try:
        run(report)
    except CheckFailed as error:
        report["status"] = str(error)
    except Exception:
        report["status"] = "local_setup_or_unexpected_failure"
    else:
        report["status"] = "passed"
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
