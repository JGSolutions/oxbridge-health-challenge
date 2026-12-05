import psycopg


def test_demo_reviewers_are_explicitly_registered():
    with psycopg.connect("dbname=health_approval") as connection:
        rows = connection.execute(
            """
            SELECT actors.identity_subject, reviewers.specialty, reviewers.active
            FROM reviewers
            JOIN actors ON actors.id = reviewers.actor_id
            WHERE actors.identity_subject LIKE 'demo:reviewer:%'
            ORDER BY actors.identity_subject
            """
        ).fetchall()

    assert rows == [
        ("demo:reviewer:nurse", "Utilization Management", True),
        ("demo:reviewer:physician", "Family Medicine", True),
    ]


def test_demo_seed_has_covered_members_and_practice_links():
    with psycopg.connect("dbname=health_approval") as connection:
        rows = connection.execute(
            """
            SELECT patients.member_number,
                   count(DISTINCT member_coverages.id),
                   count(DISTINCT member_practice_links.id)
            FROM patients
            LEFT JOIN member_coverages ON member_coverages.member_id = patients.id
            LEFT JOIN member_practice_links ON member_practice_links.member_id = patients.id
            WHERE patients.member_number LIKE 'DEMO-M-%'
            GROUP BY patients.member_number
            ORDER BY patients.member_number
            """
        ).fetchall()

    assert rows == [
        ("DEMO-M-001", 1, 1),
        ("DEMO-M-002", 1, 1),
        ("DEMO-M-003", 1, 1),
    ]


def test_demo_physician_is_both_reviewer_and_treating_provider():
    with psycopg.connect("dbname=health_approval") as connection:
        result = connection.execute(
            """
            SELECT count(*)
            FROM reviewers
            JOIN providers ON providers.actor_id = reviewers.actor_id
            JOIN member_provider_relationships
              ON member_provider_relationships.provider_id = providers.id
            JOIN patients ON patients.id = member_provider_relationships.member_id
            WHERE patients.member_number = 'DEMO-M-001'
              AND reviewers.active
            """
        ).fetchone()[0]

    assert result == 1
