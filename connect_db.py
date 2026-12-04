"""Connect to the local health_approval PostgreSQL database."""

import os

import psycopg
from dotenv import load_dotenv

load_dotenv()
DATABASE_DSN = os.getenv("DATABASE_DSN", "dbname=health_approval")


def get_database_identity() -> tuple[str, str]:
    """Return the connected database name and PostgreSQL role."""
    with psycopg.connect(DATABASE_DSN) as connection:
        row = connection.execute(
            "SELECT current_database(), current_user"
        ).fetchone()

    if row is None:
        raise RuntimeError("PostgreSQL returned no database identity")

    return row[0], row[1]


def main() -> None:
    database, user = get_database_identity()
    print(f"Connected to PostgreSQL database '{database}' as '{user}'.")


if __name__ == "__main__":
    main()
