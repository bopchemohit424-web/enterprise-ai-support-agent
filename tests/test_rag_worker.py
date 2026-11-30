import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest

from app.agent.rag_client import InvalidRagQuery, RagBusy, RagTimeout, RagUnavailable, RagWorkerClient
from app.rag.protocol import MAX_FRAME, Query, SearchRequest, Shutdown, encode_frame
from app.rag.worker import serve


@pytest.mark.parametrize("configured", [False, True])
def test_worker_settings_preserve_virtual_environment_executable(tmp_path, monkeypatch, configured):
    class Recorder(RagWorkerClient):
        def __init__(self, command, *, backend):
            self.command = command

    monkeypatch.setenv("SUPPORT_RAG_DIR", str(tmp_path))
    scripts = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
    interpreter = tmp_path / ("custom" if configured else "venv") / scripts
    if configured:
        monkeypatch.setenv("SUPPORT_RAG_PYTHON", str(interpreter))
    else:
        monkeypatch.delenv("SUPPORT_RAG_PYTHON", raising=False)

    original_resolve = Path.resolve

    def resolve_with_venv_link(path, *args, **kwargs):
        if path == interpreter:
            return tmp_path / "system-python"
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve_with_venv_link)
    assert Recorder.from_settings().command[0] == str(interpreter)


def test_worker_loads_once_uses_filters_and_rejects_malformed_input():
    query = Query.model_validate_json(
        '{"question":"What is the return policy?","as_of":"2024-12-31","policy_id":"returns","limit":2}'
    )
    request = SearchRequest(id=uuid4(), query=query)
    source = BytesIO(
        b'not json\n{"type":"shutdown"}\n{"type":"shutdown","version":2}\n'
        b'{"type":"shutdown","version":true}\n{"type":"shutdown","version":1,"version":1}\n'
        + encode_frame(request) * 2 + encode_frame(Shutdown())
    )
    sink = BytesIO()
    events = []

    @dataclass
    class Result:
        evidence: list
        status: str = "insufficient_evidence"
        as_of: str = "2024-12-31"

    class Search:
        def search(self, question, **options):
            events.append((question, options))
            return Result([])

    def load():
        events.append("loaded")
        return Search(), "transformers"

    assert serve(source, sink, load) == 0
    messages = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert [msg["type"] for msg in messages] == ["ready"] + ["error"] * 5 + ["result"] * 2 + ["stopped"]
    assert all(msg["code"] == "invalid_request" for msg in messages[1:6])
    assert messages[6]["id"] == messages[7]["id"] == str(request.id)
    assert events == ["loaded"] + [(query.question, {
        "as_of": query.as_of, "policy_id": "returns", "limit": 2,
    })] * 2


def test_worker_rejects_oversized_frame_and_startup_failure():
    sink = BytesIO()
    assert serve(BytesIO(b"x" * MAX_FRAME + b"\n"), sink, lambda: (None, "transformers")) == 1
    assert json.loads(sink.getvalue().splitlines()[-1])["code"] == "invalid_request"

    def fail():
        raise FileNotFoundError("private path")

    sink = BytesIO()
    assert serve(BytesIO(), sink, fail) == 1
    assert json.loads(sink.getvalue())["code"] == "startup_failed"
    assert b"private path" not in sink.getvalue()


def test_windows_dependency_block_is_reported_without_loading_a_real_binary():
    def fail():
        error = OSError("Sensitive binary path")
        error.winerror = 4551
        raise error

    sink = BytesIO()
    assert serve(BytesIO(), sink, fail) == 1
    assert json.loads(sink.getvalue())["code"] == "dependency_blocked"
    assert b"Sensitive binary path" not in sink.getvalue()


FAKE_WORKER = """
import json
import os
import sys
import time
from pathlib import Path

directory = Path(sys.argv[1])
scenario = sys.argv[2]
state = directory / 'started'
first = not state.exists()
with state.open('a') as stream:
    stream.write(str(os.getpid()) + '\\n')
if scenario == 'credentials':
    assert not any(key in os.environ for key in (
        'GROQ_API_KEY', 'SUPPORT_DB_PATH', 'HF_TOKEN', 'PYTHONPATH',
    ))
    assert os.environ.get('HF_HUB_OFFLINE') == '1'
if scenario == 'blocked_start':
    print('{"version":1,"type":"error","code":"dependency_blocked"}', flush=True)
    sys.exit(1)
if first and scenario == 'slow_start':
    time.sleep(10)
version = 2 if first and scenario == 'bad_handshake' else 1
print(json.dumps(dict(version=version, type='ready', backend='transformers', pid=os.getpid())), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if request['type'] == 'shutdown':
        (directory / 'stopped').write_text(str(os.getpid()))
        print('{"version":1,"type":"stopped"}', flush=True)
        break
    (directory / 'received').touch()
    if first and scenario == 'crash':
        sys.exit(2)
    if first and scenario in ('hang', 'saturate'):
        time.sleep(10 if scenario == 'hang' else 0.8)
    if first and scenario == 'malformed':
        print('this is not JSON', flush=True)
        continue
    if request['query']['question'] == 'invalid':
        print(json.dumps(dict(version=1, type='error', id=request['id'], code='invalid_query')), flush=True)
        continue
    request_id = request['id']
    if first and scenario == 'wrong_id':
        request_id = 'aabbccdd-aabb-4cdd-abcd-000000000000'
    print(json.dumps(dict(version=1, type='result', id=request_id, result=dict(
        status='insufficient_evidence', as_of='2026-11-30', evidence=[],
    ))), flush=True)
"""


@pytest.fixture
def fake(tmp_path):
    script = tmp_path / "fake_worker.py"
    script.write_text(FAKE_WORKER, encoding="utf-8")

    def create(scenario, **options):
        return RagWorkerClient(
            [sys.executable, "-u", str(script), str(tmp_path), scenario],
            restart_delay=0.03, **options,
        )
    return create


def test_client_reuses_worker_and_stops_gracefully_without_credentials(fake, tmp_path, monkeypatch):
    for name in ("GROQ_API_KEY", "SUPPORT_DB_PATH", "HF_TOKEN", "PYTHONPATH"):
        monkeypatch.setenv(name, "test-secret")
    with fake("credentials") as client:
        assert client.wait_ready(5)
        assert client.backend == "transformers"
        assert str(client.pid) == (tmp_path / "started").read_text().strip()
        for _ in range(3):
            assert client.search(Query(question="test")).status == "insufficient_evidence"
        with pytest.raises(InvalidRagQuery):
            client.search(Query(question="invalid"))
        assert client.search(Query(question="test")).status == "insufficient_evidence"
    starts = (tmp_path / "started").read_text().splitlines()
    assert starts == [(tmp_path / "stopped").read_text()]
    with pytest.raises(RagUnavailable):
        client.search(Query(question="closed"))


@pytest.mark.parametrize("scenario", ["crash", "hang", "malformed", "wrong_id"])
def test_client_fails_inflight_and_recovers_on_new_process(fake, tmp_path, scenario):
    with fake(scenario) as client:
        assert client.wait_ready(5)
        with pytest.raises(RagUnavailable):
            client.search(Query(question="first"), timeout=0.6)
        assert client.search(Query(question="retry"), timeout=5).status == "insufficient_evidence"
    assert len((tmp_path / "started").read_text().splitlines()) == 2


@pytest.mark.parametrize("scenario", ["slow_start", "bad_handshake"])
def test_client_retries_startup_without_serving_an_unready_worker(fake, tmp_path, scenario):
    with fake(scenario, startup_timeout=1) as client:
        assert client.wait_ready(8)
        assert client.search(Query(question="after handshake")).status == "insufficient_evidence"
    assert len((tmp_path / "started").read_text().splitlines()) == 2


def test_client_does_not_retry_a_windows_policy_block(fake, tmp_path):
    with fake("blocked_start") as client:
        assert not client.wait_ready(5)
        assert client.stop.is_set()
        with pytest.raises(RagUnavailable):
            client.search(Query(question="retry"))
    assert len((tmp_path / "started").read_text().splitlines()) == 1


def wait_for(condition, seconds=4):
    deadline = monotonic() + seconds
    while not condition():
        if monotonic() >= deadline:
            pytest.fail("Timed out waiting for test condition")
        sleep(0.01)


def test_client_bounds_pending_queue_and_drops_expired_jobs(fake, tmp_path):
    with fake("saturate", queue_size=1) as client, ThreadPoolExecutor(2) as executor:
        assert client.wait_ready(5)
        first = executor.submit(client.search, Query(question="in flight"))
        wait_for((tmp_path / "received").exists)
        queued = executor.submit(client.search, Query(question="expires"), timeout=0.35)
        wait_for(lambda: client.jobs.full())
        with pytest.raises(RagBusy):
            client.search(Query(question="overflow"))
        with pytest.raises(RagTimeout):
            queued.result(timeout=2)
        assert first.result(timeout=4).status == "insufficient_evidence"
        assert client.search(Query(question="later")).status == "insufficient_evidence"
    assert len((tmp_path / "started").read_text().splitlines()) == 1
