CREATE TABLE offices (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  time_zone TEXT NOT NULL            -- e.g. 'America/New_York', 'Pacific/Honolulu'
);

CREATE TABLE patients (
  id BIGSERIAL PRIMARY KEY,
  name TEXT NOT NULL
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
