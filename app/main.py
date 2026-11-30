import os
from asyncio import to_thread
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent.rag_client import RagWorkerClient

from app.api.routes import router
from app.api.business_routes import router as business_router
from app.api.chat_routes import router as chat_router
from app.core.settings import database_path
from app.db import make_engine
from app.services.unit_of_work import BusinessError


@asynccontextmanager
async def lifespan(application: FastAPI):
    engine = make_engine(database_path())
    application.state.engine = engine
    application.state.rag_worker = None
    worker = None
    try:
        if os.environ.get("SUPPORT_RAG_WORKER") == "1":
            worker = RagWorkerClient.from_settings()
            application.state.rag_worker = worker
        yield
    finally:
        try:
            if worker is not None:
                await to_thread(worker.close)
        finally:
            engine.dispose()


app = FastAPI(
    title="Enterprise AI Support Agent",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)
app.include_router(router)
app.include_router(business_router)
app.include_router(chat_router)

WEB_ROOT = Path(__file__).resolve().parent / "web"
app.mount("/ui", StaticFiles(directory=WEB_ROOT / "assets"), name="support-ui")


@app.get("/", include_in_schema=False)
def support_frontend():
    page = WEB_ROOT / "index.html"
    headers = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
    }
    if os.environ.get("RELAY_RENDER_DEMO") == "1":
        html = page.read_text(encoding="utf-8").replace(
            "<!-- hosted-demo-notice -->",
            '<p class="hosted-demo-notice">Hosted demo. Use fictional data only. Orders, sessions, and conversation history reset when the service restarts or sleeps.</p>',
            1,
        )
        return HTMLResponse(html, headers=headers)
    return FileResponse(page, headers=headers)


@app.exception_handler(BusinessError)
async def business_error(_request: Request, error: BusinessError):
    return JSONResponse(
        status_code=error.status,
        content={"detail": error.reason},
        headers={"Retry-After": "1"} if error.status == 503 else None,
    )


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, error: RequestValidationError):
    # Avoid echoing submitted values such as login passwords.
    details = [{"loc": item["loc"], "type": item["type"]} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})
