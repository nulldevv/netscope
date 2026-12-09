import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .api.network_reports import report_router
from .api.telegram import router as telegram_router
from .database import engine
from .collectors.engine import MonitoringEngine
from .api.routes import ws_manager
from .services.telegram import telegram_worker


logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    engine_task = MonitoringEngine(ws_manager.broadcast)
    await engine_task.start()
    telegram_task = asyncio.create_task(telegram_worker())
    app.state.monitor = engine_task.task
    app.state.telegram = telegram_task
    try:
        yield
    finally:
        telegram_task.cancel()
        with suppress(asyncio.CancelledError):
            await telegram_task
        await engine_task.stop()


app = FastAPI(title="NetScope API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(report_router)
app.include_router(telegram_router)


@app.get("/healthz", include_in_schema=False)
def health(request: Request):
    tasks = (getattr(request.app.state, "monitor", None), getattr(request.app.state, "telegram", None))
    healthy = all(task is not None and not task.done() for task in tasks)
    return JSONResponse({"service": "netscope", "healthy": healthy}, status_code=200 if healthy else 503)

frontend = Path(__file__).resolve().parents[1] / "frontend"
if frontend.exists():
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
