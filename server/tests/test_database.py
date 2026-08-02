import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import database
from database import migrate_schema


def test_migrate_schema_adds_unique_idempotency_key_to_existing_camera_events():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE camera_events "
                "(id INTEGER PRIMARY KEY, camera_id VARCHAR NOT NULL)"
            )
        )

        migrate_schema(connection)
        migrate_schema(connection)

        columns = {column["name"] for column in inspect(connection).get_columns("camera_events")}
        assert "idempotency_key" in columns

        connection.execute(
            text(
                "INSERT INTO camera_events (camera_id, idempotency_key) "
                "VALUES ('cam-a', 'cam-a:path/to/image.jpg')"
            )
        )
        with pytest.raises(IntegrityError):
            connection.execute(
                text(
                    "INSERT INTO camera_events (camera_id, idempotency_key) "
                    "VALUES ('cam-a', 'cam-a:path/to/image.jpg')"
                )
            )


def test_migrate_schema_backfills_first_key_and_preserves_historical_duplicates():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE camera_events "
                "(id INTEGER PRIMARY KEY, camera_id VARCHAR NOT NULL, "
                "snapshot_path VARCHAR)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO camera_events (id, camera_id, snapshot_path) VALUES "
                "(1, 'cam-a', 'path/to/image.jpg'), "
                "(2, 'cam-a', 'path/to/image.jpg'), "
                "(3, 'cam-b', 'path/to/image.jpg')"
            )
        )

        migrate_schema(connection)
        migrate_schema(connection)

        rows = connection.execute(
            text("SELECT id, idempotency_key FROM camera_events ORDER BY id")
        ).fetchall()
        assert rows == [
            (1, "5:cam-a:path/to/image.jpg"),
            (2, None),
            (3, "5:cam-b:path/to/image.jpg"),
        ]


def test_migrate_schema_moves_mixed_key_to_first_historical_event():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE camera_events "
                "(id INTEGER PRIMARY KEY, camera_id VARCHAR NOT NULL, "
                "snapshot_path VARCHAR, idempotency_key VARCHAR(1024))"
            )
        )
        connection.execute(
            text(
                "INSERT INTO camera_events "
                "(id, camera_id, snapshot_path, idempotency_key) VALUES "
                "(1, 'cam-a', 'path/to/image.jpg', NULL), "
                "(2, 'cam-a', 'path/to/image.jpg', 'cam-a:path/to/image.jpg')"
            )
        )

        migrate_schema(connection)

        rows = connection.execute(
            text("SELECT id, idempotency_key FROM camera_events ORDER BY id")
        ).fetchall()
        assert rows == [
            (1, "5:cam-a:path/to/image.jpg"),
            (2, None),
        ]


def test_migrate_schema_groups_legacy_paths_with_delimiters_by_columns():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE camera_events "
                "(id INTEGER PRIMARY KEY, camera_id VARCHAR NOT NULL, "
                "snapshot_path VARCHAR)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO camera_events (id, camera_id, snapshot_path) VALUES "
                "(1, 'cam:one', 'path/to/image.jpg'), "
                "(2, 'cam:one', 'path/to/image.jpg'), "
                "(3, 'cam', 'one/other-image.jpg'), "
                "(4, 'cam', 'one/other-image.jpg'), "
                "(5, 'cam', 'one:path'), "
                "(6, 'cam:one', 'path')"
            )
        )

        migrate_schema(connection)

        rows = connection.execute(
            text("SELECT id, idempotency_key FROM camera_events ORDER BY id")
        ).fetchall()
        assert rows == [
            (1, "7:cam:one:path/to/image.jpg"),
            (2, None),
            (3, "3:cam:one/other-image.jpg"),
            (4, None),
            (5, "3:cam:one:path"),
            (6, "7:cam:one:path"),
        ]


class _FakeConnection:
    def __init__(self, engine):
        self.engine = engine

    async def run_sync(self, _callback):
        if self.engine.failures_remaining:
            self.engine.failures_remaining -= 1
            raise OperationalError("migration", {}, Exception(self.engine.error_message))


class _FakeBegin:
    def __init__(self, engine):
        self.engine = engine

    async def __aenter__(self):
        return _FakeConnection(self.engine)

    async def __aexit__(self, *_args):
        return False


class _FakeEngine:
    def __init__(self, failures_remaining, error_message):
        self.failures_remaining = failures_remaining
        self.error_message = error_message
        self.begin_calls = 0

    def begin(self):
        self.begin_calls += 1
        return _FakeBegin(self)


@pytest.mark.asyncio
async def test_init_db_retries_bounded_database_lock(monkeypatch):
    engine = _FakeEngine(database.INIT_DB_RETRIES, "database is locked")

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database.asyncio, "sleep", no_sleep)

    with pytest.raises(OperationalError):
        await database.init_db()

    assert engine.begin_calls == database.INIT_DB_RETRIES


@pytest.mark.asyncio
async def test_init_db_does_not_retry_non_lock_operational_error(monkeypatch):
    engine = _FakeEngine(1, "no such table: camera_events")

    monkeypatch.setattr(database, "engine", engine)

    with pytest.raises(OperationalError):
        await database.init_db()

    assert engine.begin_calls == 1
