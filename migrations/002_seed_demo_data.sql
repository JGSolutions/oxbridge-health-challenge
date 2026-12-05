-- Synthetic local/demo data only; not real patient, provider, or reviewer information.
-- Matches the simplified schema in 001_schema.sql.
-- Safe to re-run: a row is inserted only when an equivalent one is absent.
BEGIN;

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

COMMIT;
