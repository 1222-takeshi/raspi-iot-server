"""
FastAPI application entry point.

Start with:
    uvicorn main:app --host 0.0.0.0 --port 8000 --reload

ESP32 devices connect via WiFi and POST sensor data to:
    POST /api/sensors/reading
"""

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from database import init_db
from routes.camera_events import router as camera_events_router
from routes.sensors import router as sensors_router
from ws_manager import manager

JST = timezone(timedelta(hours=9))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("Database initialized")
    yield


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(
    title="Raspi IoT Server",
    description="ESP32 WiFi sensor monitoring server",
    version="0.2.0",
    lifespan=lifespan,
)

app.include_router(sensors_router)
app.include_router(camera_events_router)

# Serve dashboard static files
static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/", include_in_schema=False)
async def root():
    return FileResponse(str(static_dir / "index.html"))


# ── WebSocket ─────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await manager.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(ws)


@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.now(tz=JST).isoformat()}
