-- Synthetic local/demo data only; do not use as real member/provider information.
-- Safe to re-run: natural keys make each insert/update idempotent.
BEGIN;

INSERT INTO actors (identity_subject, display_name)
VALUES
    ('demo:office:submitter', 'Demo Office Submitter'),
    ('demo:reviewer:physician', 'Demo Physician Reviewer'),
    ('demo:reviewer:nurse', 'Demo Nurse Reviewer'),
    ('demo:member:alex', 'Alex Example'),
    ('demo:member:casey', 'Casey Sample')
ON CONFLICT (identity_subject) DO UPDATE
SET display_name = EXCLUDED.display_name;

INSERT INTO practices (name, organization_npi, time_zone)
VALUES
    ('Demo Northeast Practice', '1111111112', 'America/New_York'),
    ('Demo Pacific Practice', '2222222228', 'Pacific/Honolulu')
ON CONFLICT (organization_npi) DO UPDATE
SET name = EXCLUDED.name,
    time_zone = EXCLUDED.time_zone;

-- DEMO-M-003 has no portal login: a patient record does not need one.
INSERT INTO members (member_number, first_name, last_name, date_of_birth, actor_id)
VALUES
    ('DEMO-M-001', 'Alex', 'Example', DATE '1990-01-15', (SELECT id FROM actors WHERE identity_subject = 'demo:member:alex')),
    ('DEMO-M-002', 'Casey', 'Sample', DATE '1985-06-20', (SELECT id FROM actors WHERE identity_subject = 'demo:member:casey')),
    ('DEMO-M-003', 'Jordan', 'Demo', DATE '2001-11-03', NULL)
ON CONFLICT (member_number) DO UPDATE
SET first_name = EXCLUDED.first_name,
    last_name = EXCLUDED.last_name,
    date_of_birth = EXCLUDED.date_of_birth,
    actor_id = EXCLUDED.actor_id;

INSERT INTO providers (actor_id, national_provider_id, first_name, last_name)
VALUES
    (
        (SELECT id FROM actors WHERE identity_subject = 'demo:reviewer:physician'),
        '1999999992',
        'Morgan',
        'Physician'
    ),
    (NULL, '1888888884', 'Taylor', 'Clinician')
ON CONFLICT (national_provider_id) DO UPDATE
SET actor_id = EXCLUDED.actor_id,
    first_name = EXCLUDED.first_name,
    last_name = EXCLUDED.last_name;

INSERT INTO reviewers (actor_id, specialty, active)
VALUES
    ((SELECT id FROM actors WHERE identity_subject = 'demo:reviewer:physician'), 'Family Medicine', TRUE),
    ((SELECT id FROM actors WHERE identity_subject = 'demo:reviewer:nurse'), 'Utilization Management', TRUE)
ON CONFLICT (actor_id) DO UPDATE
SET specialty = EXCLUDED.specialty,
    active = EXCLUDED.active;

INSERT INTO coverage_plans (plan_code, name)
VALUES ('DEMO-PPO', 'Demo PPO Plan')
ON CONFLICT (plan_code) DO UPDATE
SET name = EXCLUDED.name;

INSERT INTO practice_memberships (practice_id, actor_id, membership_role, active_from)
VALUES
    (
        (SELECT id FROM practices WHERE organization_npi = '1111111112'),
        (SELECT id FROM actors WHERE identity_subject = 'demo:office:submitter'),
        'submitter',
        DATE '2020-01-01'
    )
ON CONFLICT (practice_id, actor_id, active_from) DO UPDATE
SET membership_role = EXCLUDED.membership_role,
    active_to = NULL;

INSERT INTO member_practice_links (member_id, practice_id, effective_from)
VALUES
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-001'), (SELECT id FROM practices WHERE organization_npi = '1111111112'), DATE '2020-01-01'),
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-002'), (SELECT id FROM practices WHERE organization_npi = '2222222228'), DATE '2020-01-01'),
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-003'), (SELECT id FROM practices WHERE organization_npi = '1111111112'), DATE '2020-01-01')
ON CONFLICT (member_id, practice_id, effective_from) DO UPDATE
SET effective_to = NULL;

INSERT INTO member_coverages (member_id, coverage_plan_id, coverage_number, effective_from, effective_to)
VALUES
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-001'), (SELECT id FROM coverage_plans WHERE plan_code = 'DEMO-PPO'), 'DEMO-COV-001', DATE '2020-01-01', DATE '2035-12-31'),
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-002'), (SELECT id FROM coverage_plans WHERE plan_code = 'DEMO-PPO'), 'DEMO-COV-002', DATE '2020-01-01', DATE '2035-12-31'),
    ((SELECT id FROM members WHERE member_number = 'DEMO-M-003'), (SELECT id FROM coverage_plans WHERE plan_code = 'DEMO-PPO'), 'DEMO-COV-003', DATE '2020-01-01', DATE '2035-12-31')
ON CONFLICT (member_id, coverage_plan_id, effective_from) DO UPDATE
SET coverage_number = EXCLUDED.coverage_number,
    effective_to = EXCLUDED.effective_to;

-- The seeded physician is also a treating provider for DEMO-M-001, which is the
-- conflict-of-interest test case: same actor, reviewer profile, care relationship.
INSERT INTO member_provider_relationships (member_id, provider_id, effective_from)
VALUES
    (
        (SELECT id FROM members WHERE member_number = 'DEMO-M-001'),
        (SELECT id FROM providers WHERE national_provider_id = '1999999992'),
        DATE '2020-01-01'
    ),
    (
        (SELECT id FROM members WHERE member_number = 'DEMO-M-002'),
        (SELECT id FROM providers WHERE national_provider_id = '1888888884'),
        DATE '2020-01-01'
    )
ON CONFLICT (member_id, provider_id, effective_from) DO UPDATE
SET effective_to = NULL;

COMMIT;
