-- Judge submission dates on the practice's own calendar day, not the server's.
-- Offices run from Maine to Hawaii; one server date would reject a Hawaii
-- office's "today" request as already past.
BEGIN;

CREATE FUNCTION is_valid_time_zone(candidate TEXT) RETURNS BOOLEAN
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = candidate);
$$;

ALTER TABLE practices
    ADD COLUMN time_zone TEXT NOT NULL DEFAULT 'America/New_York';

ALTER TABLE practices
    ADD CONSTRAINT practices_time_zone_valid_check CHECK (is_valid_time_zone(time_zone));

UPDATE practices SET time_zone = 'America/New_York' WHERE organization_npi = '1111111112';
UPDATE practices SET time_zone = 'Pacific/Honolulu' WHERE organization_npi = '2222222228';

COMMIT;
