"""Disposable database and API fixtures for submission integration tests."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE_DSN = os.getenv(
    "TEST_DATABASE_DSN", "dbname=health_approval_test"
)


@pytest.fixture(scope="session")
def test_database() -> Iterator[str]:
    """Drop, recreate, and migrate a test-only database.

    Submission rejections commit an append-only audit row, so these tests must
    not run against the demo database. The app's module-level DSN is pointed at
    the disposable database for the test session and restored afterward.
    """
    params = conninfo_to_dict(TEST_DATABASE_DSN)
    admin_dsn = make_conninfo(**{**params, "dbname": "postgres"})
    database_name = params.get("dbname", "health_approval_test")
    identifier = sql.Identifier(database_name)

    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                identifier
            )
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))

    for migration in ("001_schema.sql", "002_seed_demo_data.sql"):
        subprocess.run(
            [
                "psql",
                "-d",
                TEST_DATABASE_DSN,
                "-v",
                "ON_ERROR_STOP=1",
                "-f",
                str(PROJECT_ROOT / "migrations" / migration),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )

    import app.db

    original_dsn = app.db.DATABASE_DSN
    app.db.DATABASE_DSN = TEST_DATABASE_DSN
    try:
        yield TEST_DATABASE_DSN
    finally:
        app.db.DATABASE_DSN = original_dsn


@pytest.fixture
def db(test_database: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(test_database, autocommit=True) as connection:
        yield connection


@pytest.fixture
def client(test_database: str):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
