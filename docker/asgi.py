"""Container startup and readiness around the existing FastAPI application."""

import os
from asyncio import Lock, to_thread
from contextlib import asynccontextmanager

from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.main import app

application_lifespan = app.router.lifespan_context

if os.environ.get("RELAY_RENDER_DEMO") == "1":
    login_slot = Lock()

    @app.middleware("http")
    async def limit_concurrent_login(request, call_next):
        if request.method != "POST" or request.url.path != "/api/v1/auth/token":
            return await call_next(request)
        # A single scrypt check uses about 64 MiB. Bound simultaneous checks.
        if login_slot.locked():
            return JSONResponse({"detail": "Sign-in is busy. Try again shortly."}, 429, headers={"Retry-After": "2"})
        async with login_slot:
            return await call_next(request)


def commerce_ready() -> bool:
    try:
        with app.state.engine.connect() as connection:
            return connection.exec_driver_sql("SELECT version_num FROM alembic_version").first() is not None
    except SQLAlchemyError:
        return False


@asynccontextmanager
async def container_lifespan(application):
    async with application_lifespan(application):
        worker = application.state.rag_worker
        if not await to_thread(commerce_ready):
            raise RuntimeError("Commerce database unavailable. Run the container prepare command.")
        if worker is None or not await to_thread(worker.wait_ready, 55):
            raise RuntimeError("ONNX worker did not become ready. Check model and index provisioning.")
        yield


app.router.lifespan_context = container_lifespan


@app.get("/health/ready", include_in_schema=False)
def ready():
    worker = app.state.rag_worker
    healthy = worker is not None and worker.ready.is_set() and commerce_ready()
    return JSONResponse({"ready": healthy}, status_code=200 if healthy else 503)
