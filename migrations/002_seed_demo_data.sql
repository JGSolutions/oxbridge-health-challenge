-- Synthetic local/demo data only; not real patient, provider, or reviewer information.
-- Matches the simplified schema in 001_schema.sql.
-- Safe to re-run: a row is inserted only when an equivalent one is absent.
BEGIN;

INSERT INTO roles (name) VALUES ('member'), ('provider'), ('reviewer'), ('admin')
ON CONFLICT (name) DO NOTHING;

-- Offices carry the time zone their calendar day is judged in.
INSERT INTO offices (name, time_zone)
SELECT v.name, v.time_zone
FROM (VALUES
    ('Demo Northeast Office', 'America/New_York'),
    ('Demo Pacific Office',    'Pacific/Honolulu')
) AS v(name, time_zone)
WHERE NOT EXISTS (SELECT 1 FROM offices o WHERE o.name = v.name);

-- Synthetic patients. The schema stores a single display name per patient.
INSERT INTO patients (name)
SELECT v.name
FROM (VALUES
    ('Alex Example'),
    ('Casey Sample'),
    ('Jordan Demo'),
    ('Riley Test'),
    ('Sam Placeholder'),
    ('Dana Mock')
) AS v(name)
WHERE NOT EXISTS (SELECT 1 FROM patients p WHERE p.name = v.name);

-- Which patients belong to which office.
INSERT INTO office_patients (office_id, patient_id)
SELECT o.id, p.id
FROM (VALUES
    ('Demo Northeast Office', 'Alex Example'),
    ('Demo Northeast Office', 'Casey Sample'),
    ('Demo Northeast Office', 'Jordan Demo'),
    ('Demo Pacific Office',   'Riley Test'),
    ('Demo Pacific Office',   'Sam Placeholder'),
    ('Demo Pacific Office',   'Dana Mock')
) AS v(office_name, patient_name)
JOIN offices o ON o.name = v.office_name
JOIN patients p ON p.name = v.patient_name
ON CONFLICT DO NOTHING;

-- Coverage spans: one still open, one expiring this year, one already expired,
-- and one that has not started yet, so date-based rules have each case to test.
INSERT INTO coverage (patient_id, start_date, end_date)
SELECT p.id, v.start_date, v.end_date
FROM (VALUES
    ('Alex Example',    DATE '2020-01-01', NULL::date),
    ('Casey Sample',    DATE '2024-01-01', DATE '2026-12-31'),
    ('Jordan Demo',     DATE '2023-01-01', DATE '2025-12-31'),
    ('Riley Test',      DATE '2027-01-01', NULL::date),
    ('Sam Placeholder', DATE '2020-01-01', NULL::date),
    ('Dana Mock',       DATE '2022-06-01', NULL::date)
) AS v(patient_name, start_date, end_date)
JOIN patients p ON p.name = v.patient_name
WHERE NOT EXISTS (
    SELECT 1 FROM coverage c
    WHERE c.patient_id = p.id AND c.start_date = v.start_date
);

-- Reviewers are the clinicians in this schema; there is no separate providers table.
INSERT INTO reviewers (name)
SELECT v.name
FROM (VALUES
    ('Morgan Physician'),
    ('Taylor Clinician'),
    ('Robin Nurse'),
    ('Jamie Specialist')
) AS v(name)
WHERE NOT EXISTS (SELECT 1 FROM reviewers r WHERE r.name = v.name);

-- Treating relationships: a reviewer must not decide a request for their own patient.
-- Morgan reviews and treats Alex, which is the conflict-of-interest case.
INSERT INTO reviewer_patients (reviewer_id, patient_id)
SELECT r.id, p.id
FROM (VALUES
    ('Morgan Physician', 'Alex Example'),
    ('Taylor Clinician', 'Casey Sample')
) AS v(reviewer_name, patient_name)
JOIN reviewers r ON r.name = v.reviewer_name
JOIN patients p ON p.name = v.patient_name
ON CONFLICT DO NOTHING;

-- Identity-service logins for the demo. The fake identity service issues an
-- unsigned bearer token '<identity_subject>|<role>', for example:
--
--     Authorization: Bearer demo:office:submitter|provider
--
-- There is no signup or login endpoint; these rows are the accounts.
-- Jordan Demo deliberately has no login: a patient record does not need one.
INSERT INTO users (identity_subject, role_name, display_name) VALUES
    ('demo:office:submitter', 'provider', 'Demo Office Submitter'),
    ('demo:office:pacific',   'provider', 'Demo Pacific Submitter'),
    ('demo:member:alex',      'member',   'Alex Example'),
    ('demo:member:casey',     'member',   'Casey Sample'),
    ('demo:member:riley',     'member',   'Riley Test'),
    ('demo:member:sam',       'member',   'Sam Placeholder'),
    ('demo:member:dana',      'member',   'Dana Mock'),
    ('demo:reviewer:morgan',  'reviewer', 'Morgan Physician'),
    ('demo:reviewer:taylor',  'reviewer', 'Taylor Clinician'),
    ('demo:reviewer:robin',   'reviewer', 'Robin Nurse'),
    ('demo:reviewer:jamie',   'reviewer', 'Jamie Specialist'),
    ('demo:admin:ops',        'admin',    'Demo Operations Admin')
ON CONFLICT (identity_subject) DO NOTHING;

-- Provider-office scope: each submitter acts for their own office.
INSERT INTO user_offices (user_id, office_id)
SELECT u.id, o.id
FROM (VALUES
    ('demo:office:submitter', 'Demo Northeast Office'),
    ('demo:office:pacific',   'Demo Pacific Office')
) AS v(identity_subject, office_name)
JOIN users u ON u.identity_subject = v.identity_subject
JOIN offices o ON o.name = v.office_name
ON CONFLICT DO NOTHING;

-- Member scope: each portal login maps to one patient.
INSERT INTO user_patients (user_id, patient_id)
SELECT u.id, p.id
FROM (VALUES
    ('demo:member:alex',  'Alex Example'),
    ('demo:member:casey', 'Casey Sample'),
    ('demo:member:riley', 'Riley Test'),
    ('demo:member:sam',   'Sam Placeholder'),
    ('demo:member:dana',  'Dana Mock')
) AS v(identity_subject, patient_name)
JOIN users u ON u.identity_subject = v.identity_subject
JOIN patients p ON p.name = v.patient_name
ON CONFLICT DO NOTHING;

-- Reviewer scope: each reviewer login maps to one reviewer profile.
INSERT INTO user_reviewers (user_id, reviewer_id)
SELECT u.id, r.id
FROM (VALUES
    ('demo:reviewer:morgan', 'Morgan Physician'),
    ('demo:reviewer:taylor', 'Taylor Clinician'),
    ('demo:reviewer:robin',  'Robin Nurse'),
    ('demo:reviewer:jamie',  'Jamie Specialist')
) AS v(identity_subject, reviewer_name)
JOIN users u ON u.identity_subject = v.identity_subject
JOIN reviewers r ON r.name = v.reviewer_name
ON CONFLICT DO NOTHING;

-- 'demo:admin:ops' is an admin and deliberately has no scope row.

COMMIT;
