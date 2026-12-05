"""Database connections for the Health Approval API.

One pool per process, opened on first use and closed on shutdown. Taking a
connection per request is cheap over a Unix socket, but not over the network
hop to a managed database: the pool keeps the handshake off the request path
and caps how many connections one task can open.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

load_dotenv()

DATABASE_DSN = os.getenv("DATABASE_DSN", "dbname=health_approval")

# Sized per task, not per fleet: keep tasks x POOL_MAX_SIZE under the
# database's max_connections (see deploy/aws.md).
POOL_MIN_SIZE = int(os.getenv("DATABASE_POOL_MIN_SIZE", "1"))
POOL_MAX_SIZE = int(os.getenv("DATABASE_POOL_MAX_SIZE", "10"))
# Long enough to ride out a managed-Postgres failover; a 2s limit did not,
# and reported a healthy database as unavailable.
CONNECT_TIMEOUT_SECONDS = float(os.getenv("DATABASE_CONNECT_TIMEOUT_SECONDS", "10"))

_pool: ConnectionPool | None = None
_pool_dsn: str | None = None


def _get_pool() -> ConnectionPool:
    """Return the pool for the configured DSN, rebuilding it if it changed.

    The tests point ``DATABASE_DSN`` at a disposable database, so the pool
    cannot be built once at import time.
    """
    global _pool, _pool_dsn
    if _pool is not None and _pool_dsn == DATABASE_DSN:
        return _pool
    if _pool is not None:
        _pool.close()
    _pool = ConnectionPool(
        DATABASE_DSN,
        min_size=POOL_MIN_SIZE,
        max_size=POOL_MAX_SIZE,
        timeout=CONNECT_TIMEOUT_SECONDS,
        kwargs={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
        open=False,
    )
    _pool_dsn = DATABASE_DSN
    _pool.open()
    return _pool


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """Borrow one connection: commit on success, roll back on an error."""
    with _get_pool().connection() as connection:
        yield connection


def check() -> None:
    """Raise if the database cannot be reached; used by the health check."""
    with connect() as connection:
        connection.execute("SELECT 1")


def close_pool() -> None:
    """Close pooled connections; safe to call more than once."""
    global _pool, _pool_dsn
    if _pool is not None:
        _pool.close()
    _pool = None
    _pool_dsn = None
