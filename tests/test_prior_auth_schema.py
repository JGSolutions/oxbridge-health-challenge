import psycopg


def test_prior_authorization_schema_contains_core_tables():
    expected_tables = {
        "actors",
        "patients",
        "practices",
        "practice_memberships",
        "member_practice_links",
        "providers",
        "member_provider_relationships",
        "coverage_plans",
        "member_coverages",
        "authorization_requests",
        "request_procedures",
        "review_assignments",
        "decisions",
        "procedure_decisions",
        "audit_events",
        "submission_attempts",
    }

    with psycopg.connect("dbname=health_approval") as connection:
        actual_tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                """
            ).fetchall()
        }

    assert expected_tables <= actual_tables


def test_prior_authorization_schema_has_integrity_constraints():
    with psycopg.connect("dbname=health_approval") as connection:
        constraints = {
            (row[0], row[1], row[2])
            for row in connection.execute(
                """
                SELECT table_name, constraint_type, constraint_name
                FROM information_schema.table_constraints
                WHERE table_schema = 'public'
                """
            ).fetchall()
        }
        indexes = {
            row[0]
            for row in connection.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE schemaname = 'public'
                """
            ).fetchall()
        }

    assert ("authorization_requests", "FOREIGN KEY", "authorization_requests_member_id_fkey") in constraints
    assert ("procedure_decisions", "CHECK", "procedure_decisions_denial_reason_check") in constraints
    assert "review_assignments_one_active_per_request" in indexes
