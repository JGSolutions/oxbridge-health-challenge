"""Apply the SQL files in ``migrations/`` in order.

Runs on psycopg rather than the ``psql`` binary, so the container image needs
no PostgreSQL client tools, and records what it applied in ``schema_migrations``
so re-running is a no-op.

Apply this as a one-off task before starting or updating the API::

    python -m app.migrate

The demo seed is skipped unless asked for; it belongs to a laptop, not a
deployment::

    python -m app.migrate --include-demo-data
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
DEMO_DATA = "002_seed_demo_data.sql"


def migration_files(include_demo_data: bool) -> list[Path]:
    """Every migration to consider, in filename order."""
    return [
        path
        for path in sorted(MIGRATIONS_DIR.glob("*.sql"))
        if include_demo_data or path.name != DEMO_DATA
    ]


def apply(dsn: str, *, include_demo_data: bool = False) -> list[str]:
    """Apply the pending migrations and return the ones that ran."""
    applied: list[str] = []
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
        connection.commit()

        done = {
            row[0]
            for row in connection.execute("SELECT version FROM schema_migrations")
        }

        for path in migration_files(include_demo_data):
            if path.name in done:
                continue
            # No parameters, so psycopg sends the whole file as one script;
            # each migration commits with the row that records it.
            connection.execute(path.read_text())
            connection.execute(
                "INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,)
            )
            connection.commit()
            applied.append(path.name)

    return applied


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", default=None, help="defaults to $DATABASE_DSN")
    parser.add_argument(
        "--include-demo-data",
        action="store_true",
        help=f"also apply {DEMO_DATA} (never do this in a deployment)",
    )
    args = parser.parse_args(argv)

    load_dotenv()
    dsn = args.dsn or os.getenv("DATABASE_DSN", "dbname=health_approval")

    applied = apply(dsn, include_demo_data=args.include_demo_data)
    if applied:
        for name in applied:
            print(f"applied {name}")
    else:
        print("already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
