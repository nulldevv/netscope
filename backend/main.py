import logging
from contextlib import asynccontextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .api import router
from .api.network_reports import report_router
from .database import engine
from .collectors.engine import MonitoringEngine
from .api.routes import ws_manager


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
    try:
        yield
    finally:
        await engine_task.stop()


app = FastAPI(title="NetScope API", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.include_router(report_router)

frontend = Path(__file__).resolve().parents[1] / "frontend"
if frontend.exists():
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
