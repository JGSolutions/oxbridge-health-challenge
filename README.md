# Health Approval

## Python setup

```sh
cd /home/jerry/Documents/health-approval
/usr/bin/python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

In fish, optionally activate it with `source .venv/bin/activate.fish`. In Bash/Zsh, use `source .venv/bin/activate`. Activation is not required; `.venv/bin/python` always works directly.

## REST API

Start the API on your machine only:

```sh
.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- `POST http://127.0.0.1:8000/authorization-requests` — submit a prior-authorization request for an eligible member
- `http://127.0.0.1:8000/docs` — interactive OpenAPI docs

For this challenge, the API accepts an unsigned demo bearer token in the format `<identity_subject>|<role>`, for example `demo:office:submitter|provider_office`. This is only a local testing stub, not authentication suitable for a real or production service; replace it with signature-verified identity tokens before deployment.

Example request (first get the seeded Northeast practice UUID with `psql -d health_approval -Atc "SELECT id FROM practices WHERE organization_npi = '1111111112';"`, then replace `<practice-UUID>`):

```sh
curl -X POST http://127.0.0.1:8000/authorization-requests -H 'Authorization: Bearer demo:office:submitter|provider_office' -H 'Content-Type: application/json' -d '{
    "practice_id": "<practice-UUID>",
    "member_number": "DEMO-M-001",
    "diagnosis_code": "M54.50",
    "service_date": "2026-12-18",
    "clinical_note": "Optional clinical context",
    "procedures": [
      {"code_system": "CPT", "procedure_code": "97110", "units": 2}
    ]
  }'
```

The endpoint checks caller/practice membership, patient–practice linkage, coverage on the service date, date limits, and procedure-unit limits. It records accepted requests plus business-rule rejections for support/audit, and it reports every problem it finds in one answer.

Every rejection — a malformed body or a broken business rule — uses one envelope, so a provider office always sees which field is wrong and what to change:

```json
{
  "detail": {
    "message": "Request not accepted; correct the listed issues.",
    "errors": [
      {
        "field": "procedures[0].units",
        "code": "units_out_of_range",
        "message": "Use 1 to 30 units per procedure; more than 30 is almost always a typo. If the plan of care really needs more, split it into separate requests."
      }
    ],
    "reference": "0f0b9f2a-2b6e-4a9d-8b8f-1c2d3e4f5a6b"
  }
}
```

`reference` is the recorded `submission_attempts.correlation_id`, so support can find a rejected attempt from a screenshot of the message.

Service dates are judged on the **practice's** calendar day, not the server's (`practices.time_zone`, an IANA zone name). Offices run from Maine to Hawaii, so a shared server date would reject a Hawaii office's request for its own today as already in the past.

## Database schema

On a fresh database, apply the migrations in order:

```sh
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/001_create_users.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/002_create_prior_authorization_schema.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/003_create_reviewers.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/004_seed_demo_data.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/005_drop_legacy_users.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/006_grant_submission_api_privileges.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/007_add_practice_time_zone.sql
```

The prior-authorization schema separates actors from members, practices, clinicians, and reviewers. It includes coverage and care relationships, authorization requests and procedure lines, review assignment history, request-level and procedure-level decisions, audit events, and submission-attempt metadata. `004_seed_demo_data.sql` adds repeatable, synthetic local data for three members, two practices, two providers, two reviewers, coverage, practice memberships, and patient–practice/provider links. The seeded physician is also a reviewer and treats `DEMO-M-001`, providing a conflict-of-interest test case. These records are not real patient or provider data.

The original `001_create_users.sql` is retained as migration history; `005_drop_legacy_users.sql` removes that starter table. The generic `users` API and table are no longer part of the project.

Schema assumptions to confirm with UM:

- Procedure units are constrained to 1–30; submissions above 30 are rejected as likely typos, with a message that says so.
- Procedure codes are checked for CPT (four digits plus a category character, such as `97110`) or HCPCS (a letter plus four digits, such as `J9035`) shape. They are not validated against a maintained CPT/HCPCS or ICD-10 code catalog, so a well-formed but retired or non-covered code still reaches a reviewer.
- Past-date and one-year-ahead service-date rules depend on the practice's current local date and belong in request validation, not static database constraints. `practices.time_zone` must be a time zone Postgres knows (`is_valid_time_zone`).
- Clinicians and practice time zones are configured per practice; nothing assumes a single national time zone.
- Identity roles come from the identity token; the database maps token subjects to actor records and practice memberships.

## Database credentials and connection

The app connects as the least-privilege PostgreSQL role `health_approval_app` over localhost with SCRAM password authentication. Its generated DSN is stored in `.env` (ignored by Git, file mode `600`); do not commit or share it. For AWS, keep this secret in Secrets Manager instead.

```sh
.venv/bin/python connect_db.py
```

Run the full test suite with:

```sh
.venv/bin/python -m pytest -q
```

The PostgreSQL service is local-only. Start it with `pkexec systemctl start postgresql`; boot-time enablement is optional.
