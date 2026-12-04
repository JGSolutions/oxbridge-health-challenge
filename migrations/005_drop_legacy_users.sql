-- Remove the generic user table from the original scaffold.
-- actors and the domain-specific member/provider/reviewer tables replace it.
BEGIN;
DROP TABLE users;
COMMIT;
