import psycopg


def test_legacy_users_table_is_removed():
    with psycopg.connect("dbname=health_approval") as connection:
        table = connection.execute("SELECT to_regclass('public.users')").fetchone()[0]

    assert table is None

