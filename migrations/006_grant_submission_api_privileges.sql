-- Least privilege for the API's request-submission path.
-- Requires the documented runtime role health_approval_app to exist.
BEGIN;

GRANT USAGE ON SCHEMA public TO health_approval_app;
GRANT SELECT ON actors, practices, practice_memberships, members,
    member_practice_links, member_coverages
TO health_approval_app;
GRANT SELECT, INSERT ON authorization_requests, request_procedures,
    audit_events, submission_attempts
TO health_approval_app;

COMMIT;
