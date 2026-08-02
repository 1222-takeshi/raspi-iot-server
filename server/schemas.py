from datetime import datetime, timezone
from typing import Optional
from pydantic import BaseModel, Field, field_serializer


class SensorReadingIn(BaseModel):
    """Payload sent by ESP32 via HTTP POST."""
    device_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Unique device name, e.g. 'work-room'",
    )
    temperature: float = Field(..., ge=-40, le=85, description="Temperature in Celsius")
    humidity: float = Field(..., ge=0, le=100, description="Relative humidity in %")


class SensorReadingOut(BaseModel):
    id: int
    device_id: str
    temperature: float
    humidity: float
    timestamp: datetime

    model_config = {"from_attributes": True}


class DeviceInfo(BaseModel):
    device_id: str
    last_seen: Optional[datetime]
    reading_count: int


class CameraEventIn(BaseModel):
    """Webhook payload sent by server_for_esp32cam on person detection."""

    camera_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-zA-Z0-9_-]+$",
        description="Camera device ID, e.g. 'esp32cam-01'",
    )
    snapshot_relative_path: Optional[str] = Field(
        None,
        max_length=512,
        description="Snapshot path on the camera server; used for retry deduplication when non-empty",
    )
    score: float = Field(..., ge=0.0, le=1.0, description="Detection confidence")
    detected_at: datetime = Field(..., description="Detection time (ISO 8601)")


class CameraEventOut(BaseModel):
    id: int
    camera_id: str
    event_type: str
    score: float
    snapshot_path: Optional[str]
    detected_at: datetime
    received_at: Optional[datetime]

    model_config = {"from_attributes": True}

    @field_serializer("detected_at", "received_at")
    def _serialize_utc(self, value: Optional[datetime]) -> Optional[str]:
        # SQLite drops tzinfo; values are stored in UTC, so restore the
        # marker explicitly or browsers will parse them as local time.
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
