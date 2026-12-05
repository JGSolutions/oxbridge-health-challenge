-- Privileges for the application role the API connects as.
-- Run after the schema and seed files, against health_approval.
--
-- The migration files are applied as the developer's own PostgreSQL role
-- (jerry), which owns the tables. health_approval_app is the login the app
-- uses at runtime, so it needs explicit grants: without them it can connect
-- but sees "permission denied" on every table.

GRANT CONNECT ON DATABASE health_approval TO health_approval_app;
GRANT USAGE ON SCHEMA public TO health_approval_app;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON ALL TABLES IN SCHEMA public
    TO health_approval_app;

GRANT USAGE, SELECT
    ON ALL SEQUENCES IN SCHEMA public
    TO health_approval_app;

-- Tables and sequences added by future migrations (run as the owner) get the
-- same grants automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO health_approval_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO health_approval_app;
