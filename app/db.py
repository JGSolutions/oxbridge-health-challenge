"""Database connections for the Health Approval API."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from dotenv import load_dotenv

load_dotenv()

DATABASE_DSN = os.getenv("DATABASE_DSN", "dbname=health_approval")


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """Open one transaction: commit on success, roll back on an error."""
    with psycopg.connect(DATABASE_DSN, connect_timeout=2) as connection:
        yield connection
