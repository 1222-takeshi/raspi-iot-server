import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
