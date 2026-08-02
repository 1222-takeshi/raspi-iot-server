import asyncio
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from sqlalchemy import Column, Integer, Float, DateTime, String, func, inspect, text
from sqlalchemy.exc import OperationalError

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./iot_data.db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
INIT_DB_RETRIES = 3
INIT_DB_RETRY_DELAY_SECONDS = 0.5
IDEMPOTENCY_BACKFILL_MIGRATION = "camera_event_idempotency_keys_v2"


def make_idempotency_key(camera_id: str, snapshot_path: str) -> str:
    """camera_idとsnapshot pathを衝突なく結合した冪等キーを返す。"""
    return f"{len(camera_id)}:{camera_id}:{snapshot_path}"


class Base(DeclarativeBase):
    pass


class SensorReading(Base):
    __tablename__ = "sensor_readings"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(String, nullable=False, default="esp32", index=True)
    temperature = Column(Float, nullable=False)
    humidity = Column(Float, nullable=False)
    timestamp = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class CameraEvent(Base):
    """Person-detection events pushed by the ESP32-CAM server webhook."""

    __tablename__ = "camera_events"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(String, nullable=False, index=True)
    event_type = Column(String, nullable=False, default="person_detected")
    score = Column(Float, nullable=False)
    snapshot_path = Column(String, nullable=True)
    idempotency_key = Column(String(1024), nullable=True)
    detected_at = Column(DateTime(timezone=True), nullable=False, index=True)
    received_at = Column(DateTime(timezone=True), server_default=func.now())


def migrate_schema(connection):
    """SQLAlchemyのcreate_allでは実行できない追加マイグレーションを適用する。"""
    columns = {column["name"] for column in inspect(connection).get_columns("camera_events")}
    if "idempotency_key" not in columns:
        try:
            connection.execute(
                text("ALTER TABLE camera_events ADD COLUMN idempotency_key VARCHAR(1024)")
            )
        except OperationalError as exc:
            # 複数workerの同時起動で別workerが先に列を追加した場合は継続する。
            message = str(exc).lower()
            if "duplicate column" not in message and "already exists" not in message:
                raise

    if "snapshot_path" in columns:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(name VARCHAR(128) PRIMARY KEY)"
            )
        )
        migration_insert = connection.execute(
            text(
                "INSERT INTO schema_migrations (name) VALUES (:name) "
                "ON CONFLICT (name) DO NOTHING"
            ),
            {"name": IDEMPOTENCY_BACKFILL_MIGRATION},
        )
        if migration_insert.rowcount == 1:
            connection.execute(
                text(
                    "UPDATE camera_events SET idempotency_key = NULL "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "AND id NOT IN ("
                    "SELECT MIN(id) FROM camera_events "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "GROUP BY camera_id, snapshot_path)"
                )
            )
            connection.execute(
                text(
                    "UPDATE camera_events SET idempotency_key = NULL "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "AND id IN ("
                    "SELECT MIN(id) FROM camera_events "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "GROUP BY camera_id, snapshot_path) "
                    "AND idempotency_key IS NOT NULL "
                    "AND idempotency_key != (LENGTH(camera_id) || ':' || camera_id || ':' || snapshot_path)"
                )
            )
            connection.execute(
                text(
                    "UPDATE camera_events SET idempotency_key = LENGTH(camera_id) || ':' || camera_id || ':' || snapshot_path "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "AND id IN ("
                    "SELECT MIN(id) FROM camera_events "
                    "WHERE snapshot_path IS NOT NULL AND snapshot_path != '' "
                    "GROUP BY camera_id, snapshot_path)"
                )
            )

    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_camera_events_idempotency_key "
            "ON camera_events (idempotency_key)"
        )
    )


async def init_db():
    for attempt in range(INIT_DB_RETRIES):
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.run_sync(migrate_schema)
            return
        except OperationalError as exc:
            is_locked = "database is locked" in str(exc).lower()
            if not is_locked or attempt == INIT_DB_RETRIES - 1:
                raise
            await asyncio.sleep(INIT_DB_RETRY_DELAY_SECONDS)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
