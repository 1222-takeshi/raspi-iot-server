from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import CameraEvent, get_db
from schemas import CameraEventIn, CameraEventOut
from ws_manager import manager

router = APIRouter(prefix="/api/camera", tags=["camera"])


# ── Ingest ────────────────────────────────────────────────────────────────────

@router.post("/events", response_model=CameraEventOut, status_code=201)
async def post_camera_event(
    payload: CameraEventIn,
    db: AsyncSession = Depends(get_db),
):
    """
    Receive a person-detection webhook from the ESP32-CAM server.

    server_for_esp32cam POSTs JSON when a person is detected
    (ESP32CAM_WEBHOOK_URL):
        {"camera_id": "esp32cam-01",
         "snapshot_relative_path": "esp32cam-01/images/xxx.jpg",
         "score": 0.87,
         "detected_at": "2026-07-11T12:00:00+00:00"}
    """
    event = CameraEvent(
        camera_id=payload.camera_id,
        event_type="person_detected",
        score=payload.score,
        snapshot_path=payload.snapshot_relative_path,
        detected_at=payload.detected_at,
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)

    # `type` lets the dashboard distinguish this from sensor readings.
    await manager.broadcast({
        "type": "camera_event",
        "id": event.id,
        "camera_id": event.camera_id,
        "event_type": event.event_type,
        "score": event.score,
        "detected_at": event.detected_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    })

    return event


# ── Query ─────────────────────────────────────────────────────────────────────

@router.get("/events", response_model=list[CameraEventOut])
async def list_camera_events(
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """Return recent camera events, newest first."""
    result = await db.execute(
        select(CameraEvent).order_by(CameraEvent.detected_at.desc()).limit(limit)
    )
    return list(result.scalars().all())
