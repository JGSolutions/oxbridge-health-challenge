-- Prior-authorization schema, consolidated to the current shape.
--
-- This replaces the original append-only history (001-009), which carried a
-- starter users table that was dropped two migrations later. Re-run against an
-- empty database to build everything the service uses.
--
-- Identity is separate from the people it represents: an actor is a login, and
-- members, providers, reviewers and practice staff point at one.
BEGIN;

-- Practices are nationwide, so a practice carries the zone its calendar day is
-- judged in (see migration 007 history and app/provider_office.py).
CREATE FUNCTION is_valid_time_zone(candidate TEXT) RETURNS BOOLEAN
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM pg_timezone_names WHERE name = candidate);
$$;

CREATE TABLE actors (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    identity_subject TEXT NOT NULL UNIQUE,
    display_name TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE members (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    member_number TEXT NOT NULL UNIQUE,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    date_of_birth DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- The patient's own portal login, if they have one. A member is a valid
    -- patient without a login.
    actor_id UUID UNIQUE REFERENCES actors(id)
);

CREATE TABLE practices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    organization_npi CHAR(10) UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    time_zone TEXT NOT NULL DEFAULT 'America/New_York',
    CONSTRAINT practices_organization_npi_format_check
        CHECK (organization_npi IS NULL OR organization_npi ~ '^[0-9]{10}$'),
    CONSTRAINT practices_time_zone_valid_check CHECK (is_valid_time_zone(time_zone))
);

-- An actor may submit on behalf of one or more practices.
CREATE TABLE practice_memberships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    practice_id UUID NOT NULL REFERENCES practices(id),
    actor_id UUID NOT NULL REFERENCES actors(id),
    membership_role TEXT NOT NULL DEFAULT 'submitter'
        CHECK (membership_role IN ('submitter', 'practice_admin')),
    active_from DATE NOT NULL DEFAULT CURRENT_DATE,
    active_to DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT practice_memberships_dates_check
        CHECK (active_to IS NULL OR active_to >= active_from),
    CONSTRAINT practice_memberships_unique_start UNIQUE (practice_id, actor_id, active_from)
);

-- A patient must be linked to the submitting practice on the service date.
CREATE TABLE member_practice_links (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id UUID NOT NULL REFERENCES members(id),
    practice_id UUID NOT NULL REFERENCES practices(id),
    effective_from DATE NOT NULL,
    effective_to DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT member_practice_links_dates_check
        CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CONSTRAINT member_practice_links_unique_start UNIQUE (member_id, practice_id, effective_from)
);

-- A provider can also be an authenticated reviewer through actor_id.
CREATE TABLE providers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_id UUID UNIQUE REFERENCES actors(id),
    national_provider_id CHAR(10) NOT NULL UNIQUE,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT providers_npi_format_check
        CHECK (national_provider_id ~ '^[0-9]{10}$')
);

-- Who treats whom. Reviewers must not decide requests for their own patients.
CREATE TABLE member_provider_relationships (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id UUID NOT NULL REFERENCES members(id),
    provider_id UUID NOT NULL REFERENCES providers(id),
    effective_from DATE NOT NULL,
    effective_to DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT member_provider_relationships_dates_check
        CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CONSTRAINT member_provider_relationships_unique_start
        UNIQUE (member_id, provider_id, effective_from)
);

CREATE TABLE coverage_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    plan_code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE member_coverages (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id UUID NOT NULL REFERENCES members(id),
    coverage_plan_id UUID NOT NULL REFERENCES coverage_plans(id),
    coverage_number TEXT NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT member_coverages_dates_check
        CHECK (effective_to IS NULL OR effective_to >= effective_from),
    CONSTRAINT member_coverages_unique_start
        UNIQUE (member_id, coverage_plan_id, effective_from)
);

-- Register reviewer profiles so assignments and decisions can target them.
CREATE TABLE reviewers (
    actor_id UUID PRIMARY KEY REFERENCES actors(id),
    specialty TEXT NOT NULL CHECK (length(trim(specialty)) > 0),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE authorization_requests (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    member_id UUID NOT NULL REFERENCES members(id),
    practice_id UUID NOT NULL REFERENCES practices(id),
    submitted_by_actor_id UUID NOT NULL REFERENCES actors(id),
    diagnosis_code TEXT NOT NULL CHECK (length(trim(diagnosis_code)) > 0),
    service_date DATE NOT NULL,
    clinical_note TEXT,
    status TEXT NOT NULL DEFAULT 'submitted'
        CHECK (status IN ('submitted', 'in_review', 'decided')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- line_number keeps the office's submission order stable for reviewers and for
-- member/office listings.
CREATE TABLE request_procedures (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    authorization_request_id UUID NOT NULL REFERENCES authorization_requests(id) ON DELETE CASCADE,
    line_number INTEGER NOT NULL,
    code_system TEXT NOT NULL CHECK (code_system IN ('CPT', 'HCPCS')),
    procedure_code TEXT NOT NULL CHECK (length(trim(procedure_code)) > 0),
    units INTEGER NOT NULL CHECK (units BETWEEN 1 AND 30),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT request_procedures_id_request_unique UNIQUE (id, authorization_request_id),
    CONSTRAINT request_procedures_line_number_positive_check CHECK (line_number >= 1),
    CONSTRAINT request_procedures_line_number_unique UNIQUE (authorization_request_id, line_number)
);

-- Assignment rows are retained after release/reassignment for history.
CREATE TABLE review_assignments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    authorization_request_id UUID NOT NULL REFERENCES authorization_requests(id),
    reviewer_actor_id UUID NOT NULL REFERENCES actors(id),
    assigned_by_actor_id UUID NOT NULL REFERENCES actors(id),
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    released_at TIMESTAMPTZ,
    release_reason TEXT,
    CONSTRAINT review_assignments_release_check
        CHECK (released_at IS NULL OR released_at >= assigned_at),
    CONSTRAINT review_assignments_reviewer_profile_fk
        FOREIGN KEY (reviewer_actor_id) REFERENCES reviewers(actor_id)
);

-- One final request-level submission, attributed to a reviewer.
CREATE TABLE decisions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    authorization_request_id UUID NOT NULL UNIQUE REFERENCES authorization_requests(id),
    reviewer_actor_id UUID NOT NULL REFERENCES actors(id),
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT decisions_id_request_unique UNIQUE (id, authorization_request_id),
    CONSTRAINT decisions_reviewer_profile_fk
        FOREIGN KEY (reviewer_actor_id) REFERENCES reviewers(actor_id)
);

CREATE TABLE procedure_decisions (
    request_procedure_id UUID PRIMARY KEY,
    authorization_request_id UUID NOT NULL,
    decision_id UUID NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('approved', 'denied')),
    denial_reason TEXT,
    decided_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT procedure_decisions_procedure_fk
        FOREIGN KEY (request_procedure_id, authorization_request_id)
        REFERENCES request_procedures(id, authorization_request_id),
    CONSTRAINT procedure_decisions_decision_fk
        FOREIGN KEY (decision_id, authorization_request_id)
        REFERENCES decisions(id, authorization_request_id),
    CONSTRAINT procedure_decisions_denial_reason_check
        CHECK (
            (outcome = 'denied' AND denial_reason IS NOT NULL AND length(trim(denial_reason)) > 0)
            OR (outcome = 'approved' AND denial_reason IS NULL)
        )
);

-- Keep event metadata free of clinical notes and other unnecessary PHI.
CREATE TABLE audit_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    authorization_request_id UUID REFERENCES authorization_requests(id),
    actor_id UUID NOT NULL REFERENCES actors(id),
    action TEXT NOT NULL CHECK (length(trim(action)) > 0),
    entity_type TEXT NOT NULL CHECK (length(trim(entity_type)) > 0),
    entity_id UUID NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    details JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(details) = 'object')
);

-- Store outcome/correlation metadata, not the submitted clinical payload.
CREATE TABLE submission_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    correlation_id UUID NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    actor_id UUID NOT NULL REFERENCES actors(id),
    practice_id UUID NOT NULL REFERENCES practices(id),
    authorization_request_id UUID REFERENCES authorization_requests(id),
    outcome TEXT NOT NULL CHECK (outcome IN ('accepted', 'rejected')),
    failure_codes TEXT[] NOT NULL DEFAULT '{}',
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT submission_attempts_result_check CHECK (
        (outcome = 'accepted' AND authorization_request_id IS NOT NULL AND cardinality(failure_codes) = 0)
        OR (outcome = 'rejected' AND authorization_request_id IS NULL AND cardinality(failure_codes) > 0)
    )
);

CREATE UNIQUE INDEX review_assignments_one_active_per_request
    ON review_assignments (authorization_request_id)
    WHERE released_at IS NULL;
CREATE INDEX review_assignments_reviewer_active_idx
    ON review_assignments (reviewer_actor_id, assigned_at)
    WHERE released_at IS NULL;
CREATE INDEX member_practice_links_lookup_idx
    ON member_practice_links (member_id, practice_id, effective_from, effective_to);
CREATE INDEX member_provider_relationships_lookup_idx
    ON member_provider_relationships (member_id, provider_id, effective_from, effective_to);
CREATE INDEX member_coverages_lookup_idx
    ON member_coverages (member_id, effective_from, effective_to);
CREATE INDEX authorization_requests_member_idx
    ON authorization_requests (member_id, created_at DESC);
CREATE INDEX authorization_requests_practice_idx
    ON authorization_requests (practice_id, created_at DESC);
CREATE INDEX authorization_requests_queue_idx
    ON authorization_requests (status, submitted_at);
CREATE INDEX request_procedures_request_idx
    ON request_procedures (authorization_request_id);
CREATE INDEX audit_events_request_time_idx
    ON audit_events (authorization_request_id, occurred_at);
CREATE INDEX submission_attempts_practice_time_idx
    ON submission_attempts (practice_id, received_at DESC);

COMMIT;
