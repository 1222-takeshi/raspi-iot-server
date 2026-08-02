import logging
from typing import Optional

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from database import CameraEvent, get_db, make_idempotency_key
from schemas import CameraEventIn, CameraEventOut
from ws_manager import manager

router = APIRouter(prefix="/api/camera", tags=["camera"])
logger = logging.getLogger(__name__)


def _idempotency_key(payload: CameraEventIn) -> Optional[str]:
    """同じsnapshotの再送で変わらない冪等キーを返す。

    旧送信元がsnapshot pathを省略した場合も受信は継続するが、イベントを
    一意に識別できないため安全な重複排除は行えない。
    """
    if not payload.snapshot_relative_path:
        return None
    return make_idempotency_key(payload.camera_id, payload.snapshot_relative_path)


# ── Ingest ────────────────────────────────────────────────────────────────────

@router.post("/events", response_model=CameraEventOut, status_code=201)
async def post_camera_event(
    payload: CameraEventIn,
    response: Response,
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

    ``camera_id`` と ``snapshot_relative_path`` で1イベントを識別する。同じ
    snapshotの再送には既存イベントをHTTP 200で返し、dashboardへの通知を
    二重送信しない。
    """
    idempotency_key = _idempotency_key(payload)
    if idempotency_key is not None:
        result = await db.execute(
            select(CameraEvent).where(CameraEvent.idempotency_key == idempotency_key)
        )
        existing = result.scalar_one_or_none()
        if existing is not None:
            response.status_code = 200
            return existing

    event = CameraEvent(
        camera_id=payload.camera_id,
        event_type="person_detected",
        score=payload.score,
        snapshot_path=payload.snapshot_relative_path,
        idempotency_key=idempotency_key,
        detected_at=payload.detected_at,
    )
    db.add(event)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if idempotency_key is None:
            raise
        result = await db.execute(
            select(CameraEvent).where(CameraEvent.idempotency_key == idempotency_key)
        )
        existing = result.scalar_one_or_none()
        if existing is None:
            raise
        response.status_code = 200
        return existing
    await db.refresh(event)

    # `type` lets the dashboard distinguish this from sensor readings.
    try:
        await manager.broadcast({
            "type": "camera_event",
            "id": event.id,
            "camera_id": event.camera_id,
            "event_type": event.event_type,
            "score": event.score,
            "detected_at": event.detected_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    except Exception:
        # DB登録は成功しているため、dashboard通知失敗で送信側に再送を促さない。
        logger.exception("Camera event %s stored but dashboard broadcast failed", event.id)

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
