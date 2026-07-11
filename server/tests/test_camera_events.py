"""Tests for the camera person-detection webhook endpoint.

The ESP32-CAM server (server_for_esp32cam) POSTs this exact payload when a
person is detected:

    {"camera_id": "esp32cam-01",
     "snapshot_relative_path": "esp32cam-01/images/xxx.jpg",
     "score": 0.87,
     "detected_at": "2026-07-11T12:00:00+00:00"}
"""

import sys
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402

PAYLOAD = {
    "camera_id": "esp32cam-01",
    "snapshot_relative_path": "esp32cam-01/images/image_x.jpg",
    "score": 0.87,
    "detected_at": "2026-07-11T12:00:00+00:00",
}


@pytest_asyncio.fixture()
async def client():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_post_camera_event_stores_and_returns_event(client):
    response = await client.post("/api/camera/events", json=PAYLOAD)

    assert response.status_code == 201
    body = response.json()
    assert body["camera_id"] == "esp32cam-01"
    assert body["score"] == 0.87
    assert body["event_type"] == "person_detected"
    assert body["id"] == 1


@pytest.mark.asyncio
async def test_camera_events_listed_newest_first(client):
    await client.post("/api/camera/events", json=PAYLOAD)
    await client.post(
        "/api/camera/events",
        json={**PAYLOAD, "detected_at": "2026-07-11T13:00:00+00:00", "score": 0.5},
    )

    response = await client.get("/api/camera/events")

    assert response.status_code == 200
    events = response.json()
    assert len(events) == 2
    assert events[0]["score"] == 0.5  # newest first


@pytest.mark.asyncio
async def test_rejects_invalid_camera_id(client):
    response = await client.post(
        "/api/camera/events", json={**PAYLOAD, "camera_id": "../etc/passwd"}
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_rejects_out_of_range_score(client):
    response = await client.post(
        "/api/camera/events", json={**PAYLOAD, "score": 1.5}
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_detected_at_serializes_as_utc_with_offset(client):
    """SQLite drops tzinfo on round-trip; without an explicit UTC serializer
    the API would return a naive string that browsers parse as local time,
    shifting the dashboard display by the local UTC offset."""
    await client.post("/api/camera/events", json=PAYLOAD)

    response = await client.get("/api/camera/events")

    detected_at = response.json()[0]["detected_at"]
    assert detected_at.endswith("Z") or "+00:00" in detected_at
    assert detected_at.startswith("2026-07-11T12:00:00")
