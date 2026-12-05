CREATE TABLE roles (
  name TEXT PRIMARY KEY             -- 'member','provider','reviewer','admin'
);

-- One row per caller login. identity_subject is the 'user ID' the identity
-- service puts in the token; role_name is the group whose API surface they
-- use. There is no password or session column: the token itself is the
-- (local, fake) credential, and there is no signup or login endpoint.
--
-- New groups (auditors next) add a roles row and, if they need a data scope,
-- a new scope table. The existing tables are not changed. Admins see
-- everything and deliberately have no scope row.
CREATE TABLE users (
  id BIGSERIAL PRIMARY KEY,
  identity_subject TEXT NOT NULL UNIQUE,
  role_name TEXT NOT NULL REFERENCES roles(name),
  display_name TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE offices (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  time_zone TEXT NOT NULL,           -- e.g. 'America/New_York', 'Pacific/Honolulu'
  -- Decision webhook: when a reviewer decides one of this office's requests,
  -- the office is told at this URL. NULL means the office has not asked to be
  -- notified, so nothing is sent; a secret is optional and signs deliveries.
  webhook_url TEXT CHECK (
    webhook_url IS NULL OR webhook_url ~ '^https?://[^[:space:]]+$'
  ),
  webhook_secret TEXT CHECK (
    webhook_secret IS NULL OR webhook_url IS NOT NULL
  )
);

-- Provider-office staff may act only for the offices listed here; a provider
-- user with no row here can submit for and see no office's requests.
CREATE TABLE user_offices (
  user_id BIGINT NOT NULL REFERENCES users(id),
  office_id BIGINT NOT NULL REFERENCES offices(id),
  PRIMARY KEY (user_id, office_id)
);

CREATE TABLE patients (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL
);

-- A member's portal login. One login per patient and one patient per login,
-- so "my requests" is unambiguous. A patient without a login is still valid.
CREATE TABLE user_patients (
  user_id BIGINT PRIMARY KEY REFERENCES users(id),
  patient_id BIGINT NOT NULL UNIQUE REFERENCES patients(id)
);

CREATE TABLE office_patients (       -- which patients belong to which office
  office_id BIGINT REFERENCES offices(id),
  patient_id BIGINT REFERENCES patients(id),
  PRIMARY KEY (office_id, patient_id)
);

CREATE TABLE coverage (
  id BIGSERIAL PRIMARY KEY,
  patient_id BIGINT NOT NULL REFERENCES patients(id),
  start_date DATE NOT NULL,
  end_date DATE                      -- NULL = still active
);

CREATE TABLE reviewers (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL
);

-- A reviewer's login profile. The role gives access to the review surface;
-- this row identifies which reviewer record the caller decides as.
CREATE TABLE user_reviewers (
  user_id BIGINT PRIMARY KEY REFERENCES users(id),
  reviewer_id BIGINT NOT NULL UNIQUE REFERENCES reviewers(id)
);

CREATE TABLE reviewer_patients (     -- "this physician treats this patient"
  reviewer_id BIGINT REFERENCES reviewers(id),
  patient_id BIGINT REFERENCES patients(id),
  PRIMARY KEY (reviewer_id, patient_id)
);

CREATE TABLE requests (
  id BIGSERIAL PRIMARY KEY,
  office_id BIGINT NOT NULL REFERENCES offices(id),
  patient_id BIGINT NOT NULL REFERENCES patients(id),
  diagnosis_icd10 TEXT NOT NULL,
  date_of_service DATE NOT NULL,
  clinical_note TEXT,                -- internal only, never shown to members
  status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (status IN ('PENDING','IN_REVIEW','DECIDED')),
  assigned_reviewer_id BIGINT REFERENCES reviewers(id),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE request_procedures (
  id BIGSERIAL PRIMARY KEY,
  request_id BIGINT NOT NULL REFERENCES requests(id),
  code TEXT NOT NULL,                -- CPT or HCPCS
  units INT NOT NULL CHECK (units >= 1),
  decision TEXT CHECK (decision IN ('APPROVED','DENIED')),
  denial_reason TEXT,
  decided_by BIGINT REFERENCES reviewers(id),
  decided_at TIMESTAMPTZ,
  -- the audit failure can't happen: a decision without a decider is impossible
  CHECK (decision IS NULL OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)),
  CHECK (decision IS DISTINCT FROM 'DENIED' OR denial_reason IS NOT NULL)
);

CREATE TABLE audit_events (
  id BIGSERIAL PRIMARY KEY,
  at TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  request_id BIGINT,
  detail JSONB
);

-- append-only: no edits, no deletes, ever
CREATE FUNCTION audit_is_append_only() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_events is append-only'; END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER audit_no_change BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION audit_is_append_only();

-- A request with a decision is final, and deleting a request would erase the
-- trail an auditor follows from audit_events back to its current state.
CREATE FUNCTION requests_are_final() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'requests cannot be deleted; the audit trail must remain';
    END IF;

    IF OLD.status = 'DECIDED' THEN
        RAISE EXCEPTION 'a decided request is final';
    END IF;

    IF NEW.assigned_reviewer_id IS DISTINCT FROM OLD.assigned_reviewer_id THEN
        IF coalesce(current_setting('app.actor', true), '') = '' THEN
            RAISE EXCEPTION 'app.actor is required to change the assigned reviewer';
        END IF;
    END IF;

    IF NEW.status = 'DECIDED' THEN
        IF NEW.assigned_reviewer_id IS NULL THEN
            RAISE EXCEPTION 'a request cannot be decided without an assigned reviewer';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM request_procedures WHERE request_id = NEW.id
        ) THEN
            RAISE EXCEPTION 'a request cannot be decided without procedures';
        END IF;
        IF EXISTS (
            SELECT 1 FROM request_procedures
            WHERE request_id = NEW.id
              AND (decision IS NULL OR decided_by IS NULL OR decided_at IS NULL)
        ) THEN
            RAISE EXCEPTION 'every procedure must be decided before the request is decided';
        END IF;
        IF EXISTS (
            SELECT 1 FROM request_procedures
            WHERE request_id = NEW.id
              AND decided_by IS DISTINCT FROM NEW.assigned_reviewer_id
        ) THEN
            RAISE EXCEPTION 'every procedure must be decided by the assigned reviewer';
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER requests_are_final
BEFORE UPDATE OR DELETE ON requests
FOR EACH ROW EXECUTE FUNCTION requests_are_final();

-- A procedure decision is final, and changing it requires an identified actor.
CREATE FUNCTION procedure_decisions_are_final() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.decision IS NOT NULL
           AND coalesce(current_setting('app.actor', true), '') = '' THEN
            RAISE EXCEPTION 'app.actor is required to decide a procedure';
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        IF OLD.decision IS NOT NULL THEN
            RAISE EXCEPTION 'decided procedures are final';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.decision IS NOT NULL THEN
        RAISE EXCEPTION 'decided procedures are final';
    END IF;

    IF NEW.decision IS NOT NULL
       AND coalesce(current_setting('app.actor', true), '') = '' THEN
        RAISE EXCEPTION 'app.actor is required to decide a procedure';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER procedure_decisions_are_final
BEFORE INSERT OR UPDATE OR DELETE ON request_procedures
FOR EACH ROW EXECUTE FUNCTION procedure_decisions_are_final();

-- At commit, a submitted procedure must have a request.submitted audit row.
-- The application records it after inserting all procedures, in the same
-- transaction; a direct INSERT that skips the audit fails here.
CREATE FUNCTION procedure_submissions_have_audit() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM audit_events
        WHERE request_id = NEW.request_id
          AND action = 'request.submitted'
    ) THEN
        RAISE EXCEPTION 'a request procedure needs a request.submitted audit event';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER procedure_submissions_have_audit
AFTER INSERT ON request_procedures
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION procedure_submissions_have_audit();

-- At commit, a decided procedure must have a review.decided audit row. The
-- request status trigger writes it after all procedure rows are updated.
CREATE FUNCTION procedure_decisions_have_audit() RETURNS trigger AS $$
BEGIN
    IF NEW.decision IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM audit_events
        WHERE request_id = NEW.request_id
          AND action = 'review.decided'
          AND at >= transaction_timestamp()
    ) THEN
        RAISE EXCEPTION 'a procedure decision needs a review.decided audit event in the same transaction';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER procedure_decisions_have_audit
AFTER INSERT OR UPDATE ON request_procedures
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION procedure_decisions_have_audit();

-- Assignment and decision changes write their own audit rows. The application
-- sets app.actor (the identity subject) and app.audit_action (review.claimed or
-- review.reassigned) in the same transaction; a direct change without them
-- fails, so an approved request cannot lose its approver.
CREATE FUNCTION audit_request_change() RETURNS trigger AS $$
DECLARE
    actor TEXT := nullif(current_setting('app.actor', true), '');
    action TEXT := nullif(current_setting('app.audit_action', true), '');
    procedure_rows JSONB;
BEGIN
    IF NEW.assigned_reviewer_id IS DISTINCT FROM OLD.assigned_reviewer_id THEN
        IF actor IS NULL OR action IS NULL THEN
            RAISE EXCEPTION 'app.actor and app.audit_action are required for reviewer assignment changes';
        END IF;
        INSERT INTO audit_events (actor, action, request_id, detail)
        VALUES (
            actor,
            action,
            NEW.id,
            jsonb_build_object(
                'reviewer_id', NEW.assigned_reviewer_id,
                'from_reviewer_id', OLD.assigned_reviewer_id,
                'to_reviewer_id', NEW.assigned_reviewer_id,
                'previous_status', OLD.status,
                'status', NEW.status
            )
        );
    END IF;

    IF NEW.status = 'DECIDED' AND OLD.status IS DISTINCT FROM 'DECIDED' THEN
        IF actor IS NULL THEN
            RAISE EXCEPTION 'app.actor is required to decide a request';
        END IF;

        SELECT jsonb_agg(
            jsonb_build_object(
                'id', id,
                'decision', decision,
                'reason', denial_reason
            )
            ORDER BY id
        )
        INTO procedure_rows
        FROM request_procedures
        WHERE request_id = NEW.id;

        INSERT INTO audit_events (actor, action, request_id, detail)
        VALUES (
            actor,
            'review.decided',
            NEW.id,
            jsonb_build_object(
                'reviewer_id', NEW.assigned_reviewer_id,
                'procedures', procedure_rows,
                'previous_status', OLD.status,
                'status', NEW.status
            )
        );
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER audit_request_change
AFTER UPDATE ON requests
FOR EACH ROW EXECUTE FUNCTION audit_request_change();
