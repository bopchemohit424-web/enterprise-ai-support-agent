"""Supervise one persistent retrieval worker from the API environment."""

import os
import subprocess
from collections.abc import Sequence
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from app.rag.protocol import (
    RESPONSE, Envelope, FrameError, Query, Ready, SearchRequest, SearchResponse,
    SearchResult, Shutdown, Stopped, WorkerError, decode_frame, encode_frame, read_frame,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_KEYS = {
    "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE",
    "HOME", "XDG_STATE_HOME", "ONEDRIVE", "ONEDRIVECONSUMER", "ONEDRIVECOMMERCIAL",
    "SUPPORT_RAG_DIR", "SUPPORT_RAG_BACKEND",
}


class RagUnavailable(RuntimeError):
    pass


class RagTimeout(RagUnavailable):
    pass


class RagBusy(RagUnavailable):
    pass


class RagDependencyBlocked(RagUnavailable):
    pass


class InvalidRagQuery(ValueError):
    pass


def worker_environment() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in ENV_KEYS} | {
        "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
    }
    if os.environ.get("RELAY_RENDER_DEMO") == "1":
        env["OPENBLAS_NUM_THREADS"] = "1"
    return env


def worker_launch(command: Sequence[str]) -> tuple[Sequence[str], dict[str, str]]:
    env = worker_environment()
    if os.name != "nt":
        return command, env
    executable = Path(command[0]).resolve()
    config = executable.parent.parent / "pyvenv.cfg"
    if executable.parent.name.casefold() != "scripts" or not config.is_file():
        return command, env

    # A Windows venv python.exe redirects to another process. Launch the actual
    # interpreter with the same venv marker so killing our child kills inference.
    for line in config.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip().casefold() == "home":
            home = Path(value.strip())
            base = home / executable.name
            if home.is_absolute() and base.is_file() and base.resolve() != executable:
                env["__PYVENV_LAUNCHER__"] = str(executable)
                return (str(base), *command[1:]), env
    raise OSError("Cannot determine the base Python for the Windows RAG environment")


class WorkerPipe:
    """Move blocking pipe operations off the supervisor thread."""

    def __init__(self, command: Sequence[str], backend: str | None = None):
        args, env = worker_launch(command)
        if backend is not None:
            env["SUPPORT_RAG_BACKEND"] = backend
        self.process = subprocess.Popen(
            args, cwd=PROJECT_ROOT, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.inbox: Queue[bytes | Exception] = Queue(maxsize=2)
        self.outbox: Queue[bytes | None] = Queue(maxsize=1)
        self.failed = Event()
        self.reader = Thread(target=self._read, daemon=True)
        self.writer = Thread(target=self._write, daemon=True)
        self.reader.start()
        self.writer.start()

    def _read(self):
        try:
            while True:
                self.inbox.put_nowait(read_frame(self.process.stdout))
        except (OSError, EOFError, FrameError, Full) as error:
            try:
                self.inbox.put_nowait(error)
            except Full:
                self.failed.set()

    def _write(self):
        try:
            while (frame := self.outbox.get()) is not None:
                self.process.stdin.write(frame)
                self.process.stdin.flush()
        except OSError:
            self.failed.set()

    def send(self, message: Envelope):
        try:
            self.outbox.put_nowait(encode_frame(message))
        except Full as error:
            raise RagUnavailable("Worker input pipe is busy") from error

    def receive(self, deadline: float, stop: Event):
        while not stop.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RagTimeout("RAG worker deadline exceeded")
            if self.failed.is_set():
                raise RagUnavailable("RAG worker pipe failed")
            try:
                item = self.inbox.get(timeout=min(0.05, remaining))
            except Empty:
                continue
            if isinstance(item, Exception):
                raise RagUnavailable("RAG worker pipe closed or returned an invalid frame") from item
            try:
                return decode_frame(item, RESPONSE)
            except (ValidationError, FrameError) as error:
                raise RagUnavailable("Malformed RAG worker response") from error
        raise RagUnavailable("RAG worker is shutting down")

    def dispose(self, *, graceful: bool):
        try:
            if graceful and self.process.poll() is None:
                try:
                    self.send(Shutdown())
                    deadline = monotonic() + 2
                    if isinstance(self.receive(deadline, Event()), Stopped):
                        self.process.wait(timeout=max(0, deadline - monotonic()))
                except (RagUnavailable, subprocess.TimeoutExpired):
                    pass
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=2)
        finally:
            # Killing/exiting releases a writer blocked in the OS pipe.
            try:
                self.outbox.put_nowait(None)
            except Full:
                pass
            self.reader.join(timeout=1)
            self.writer.join(timeout=1)
            # Never close a buffered pipe from under a blocked I/O thread.
            if not self.reader.is_alive():
                self.process.stdout.close()
            if not self.writer.is_alive():
                self.process.stdin.close()


@dataclass(frozen=True)
class Job:
    request: SearchRequest
    deadline: float
    future: Future[SearchResult]


class RagWorkerClient:
    def __init__(
        self, command: Sequence[str], *, queue_size: int = 4, startup_timeout: float = 60,
        request_timeout: float = 5, restart_delay: float = 0.25, backend: str | None = None,
    ):
        if queue_size < 1 or min(startup_timeout, request_timeout, restart_delay) <= 0:
            raise ValueError("Worker limits must be positive")
        self.command = tuple(command)
        self.configured_backend = backend
        self.jobs: Queue[Job] = Queue(maxsize=queue_size)
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.restart_delay = restart_delay
        self.stop = Event()
        self.ready = Event()
        self.lock = Lock()
        self.backend: str | None = None
        self.pid: int | None = None
        self.thread = Thread(target=self._supervise, name="rag-supervisor", daemon=True)
        self.thread.start()

    @classmethod
    def from_settings(cls):
        from app.rag.settings import backend_root, runtime_root, selected_backend

        scripts = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
        root = runtime_root()
        default = root / "venv" / scripts
        # On POSIX the venv executable is often a symlink to the base Python.
        # Launch it through the venv path so Python finds that venv's pyvenv.cfg.
        interpreter = Path(os.environ.get("SUPPORT_RAG_PYTHON", default)).expanduser().absolute()
        backend = selected_backend()
        if "SUPPORT_RAG_BACKEND" not in os.environ and (backend_root(root, "onnx") / "active-index").is_file():
            backend = "onnx"
        return cls([str(interpreter), "-E", "-s", "-m", "app.rag.worker"], backend=backend)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def wait_ready(self, timeout: float) -> bool:
        deadline = monotonic() + timeout
        while not self.stop.is_set():
            if self.ready.is_set():
                return True
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            self.ready.wait(min(remaining, 0.05))
        return False

    def search(self, query: Query, *, timeout: float | None = None) -> SearchResult:
        budget = self.request_timeout if timeout is None else timeout
        if budget <= 0:
            raise ValueError("Timeout must be positive")
        job = Job(SearchRequest(id=uuid4(), query=query), monotonic() + budget, Future())
        with self.lock:
            if self.stop.is_set():
                raise RagUnavailable("RAG worker is closed")
            try:
                self.jobs.put_nowait(job)
            except Full as error:
                raise RagBusy("RAG request queue is full") from error
        try:
            return job.future.result(timeout=max(0, job.deadline - monotonic()))
        except FutureTimeout as error:
            job.future.cancel()
            raise RagTimeout("RAG request deadline exceeded") from error

    def close(self):
        with self.lock:
            self.stop.set()
        self.thread.join(timeout=8)
        if self.thread.is_alive():
            raise RagUnavailable("RAG supervisor did not stop within its shutdown budget")

    def _serve(self, pipe: WorkerPipe):
        handshake = pipe.receive(monotonic() + self.startup_timeout, self.stop)
        if isinstance(handshake, WorkerError) and handshake.id is None and handshake.code == "dependency_blocked":
            raise RagDependencyBlocked("Windows blocked a RAG worker dependency")
        if not isinstance(handshake, Ready) or handshake.pid != pipe.process.pid:
            raise RagUnavailable("RAG worker failed its startup handshake")
        self.backend = handshake.backend
        self.pid = pipe.process.pid
        self.ready.set()
        while not self.stop.is_set():
            if pipe.process.poll() is not None or pipe.failed.is_set():
                raise RagUnavailable("RAG worker exited")
            try:
                job = self.jobs.get(timeout=0.05)
            except Empty:
                continue
            if not job.future.set_running_or_notify_cancel():
                continue
            if monotonic() >= job.deadline:
                job.future.set_exception(RagTimeout("RAG request expired in the queue"))
                continue
            try:
                pipe.send(job.request)
                reply = pipe.receive(job.deadline, self.stop)
                if isinstance(reply, WorkerError) and reply.id == job.request.id and reply.code == "dependency_blocked":
                    raise RagDependencyBlocked("Windows blocked a RAG worker dependency")
                if isinstance(reply, WorkerError) and reply.id == job.request.id and reply.code == "invalid_query":
                    job.future.set_exception(InvalidRagQuery("Question exceeds the retrieval model's input limits"))
                elif isinstance(reply, SearchResponse) and reply.id == job.request.id:
                    job.future.set_result(reply.result)
                else:
                    raise RagUnavailable("RAG worker failed or returned an unexpected response")
            except RagUnavailable as error:
                job.future.set_exception(error)
                raise

    def _supervise(self):
        delay = self.restart_delay
        try:
            while not self.stop.is_set():
                pipe = None
                graceful = False
                try:
                    pipe = WorkerPipe(self.command, self.configured_backend)
                    self._serve(pipe)
                    graceful = True
                except RagDependencyBlocked:
                    # An enforced signing block is permanent for this process.
                    return
                except (OSError, RagUnavailable):
                    if self.ready.is_set():
                        delay = self.restart_delay
                finally:
                    self.ready.clear()
                    self.pid = None
                    if pipe is not None:
                        pipe.dispose(graceful=graceful)
                if not self.stop.wait(delay):
                    delay = min(delay * 2, 10)
        finally:
            with self.lock:
                self.stop.set()
                while True:
                    try:
                        job = self.jobs.get_nowait()
                    except Empty:
                        break
                    if job.future.set_running_or_notify_cancel():
                        job.future.set_exception(RagUnavailable("RAG worker is closed"))
