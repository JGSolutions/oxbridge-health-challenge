-- Register reviewer profiles and ensure review assignments/decisions target them.
BEGIN;

CREATE TABLE reviewers (
    actor_id UUID PRIMARY KEY REFERENCES actors(id),
    specialty TEXT NOT NULL CHECK (length(trim(specialty)) > 0),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE review_assignments
    ADD CONSTRAINT review_assignments_reviewer_profile_fk
    FOREIGN KEY (reviewer_actor_id) REFERENCES reviewers(actor_id);

ALTER TABLE decisions
    ADD CONSTRAINT decisions_reviewer_profile_fk
    FOREIGN KEY (reviewer_actor_id) REFERENCES reviewers(actor_id);

COMMIT;
