-- Least privilege for the API's runtime role.
-- Requires the documented runtime role health_approval_app to exist.
BEGIN;

GRANT USAGE ON SCHEMA public TO health_approval_app;

-- Reads for submission checks and for the office/member listings.
GRANT SELECT ON actors, practices, practice_memberships, members,
    member_practice_links, member_coverages, decisions, procedure_decisions
TO health_approval_app;

-- Writes the submission path owns.
GRANT SELECT, INSERT ON authorization_requests, request_procedures,
    audit_events, submission_attempts
TO health_approval_app;

COMMIT;
