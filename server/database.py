import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from sqlalchemy import Column, Integer, Float, DateTime, String, func, inspect, text
from sqlalchemy.exc import OperationalError

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./iot_data.db")

engine = create_async_engine(DATABASE_URL, echo=False)
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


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

    connection.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_camera_events_idempotency_key "
            "ON camera_events (idempotency_key)"
        )
    )


async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(migrate_schema)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
