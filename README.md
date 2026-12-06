# Health Approval

## How to run it

Follow the steps in order. This runs the app on your own machine only.

### Step 1 — Install prerequisites

You need:

- Python 3.11 or newer
- PostgreSQL running locally
- `psql` on your `PATH`

Check them:

```sh
python3 --version
psql --version
```

### Step 2 — Set up the Python environment

From the project folder:

```sh
cd <PROJECT_FOLDER>
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

Optional: activate the environment with `source .venv/bin/activate` (Bash/Zsh) or `source .venv/bin/activate.fish` (fish). Activation is not required — the commands below call `.venv/bin/python` directly, which always works.

### Step 3 — Start PostgreSQL

```sh
pkexec systemctl start postgresql
```

### Step 4 — Create the database

```sh
createdb health_approval
```

If a database from an earlier run is in the way, rebuild it from scratch:

```sh
psql -d postgres -c "DROP DATABASE IF EXISTS health_approval WITH (FORCE);"
createdb health_approval
```

### Step 5 — Apply the schema and demo data

Apply the files in order to the empty database:

```sh
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/001_schema.sql
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/002_seed_demo_data.sql
```

### Step 6 — Point the app at the database

The app reads `DATABASE_DSN` from `.env` and defaults to `dbname=health_approval`. Create `.env` with:

```sh
echo "DATABASE_DSN=dbname=health_approval" > .env
```

Keep `.env` out of Git. To use a different server, change the DSN.

### Step 7 — Start the API

```sh
.venv/bin/uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Leave it running. Open `http://127.0.0.1:8000/docs` — interactive OpenAPI docs

Requests need a demo bearer token in the form `<identity_subject>|<role>`, where
the role is one of `provider`, `member`, `reviewer`, `admin`, for example:

```sh
curl http://127.0.0.1:8000/healthz

curl http://127.0.0.1:8000/reviewer/queue \
  -H 'Authorization: Bearer demo:reviewer:taylor|reviewer'

curl http://127.0.0.1:8000/member/requests \
  -H 'Authorization: Bearer demo:member:alex|member'
```

A member sees their own requests and, for each procedure, whether it was
approved or denied. The clinical note and the reviewers' denial reasons stay
internal, so they are not part of that response at all.

```sh
curl 'http://127.0.0.1:8000/authorization-requests' \
  -H 'Authorization: Bearer demo:office:submitter|provider'
```

An office sees every request submitted for the offices linked to its login,
newest first, and the detail endpoint normally includes `denial_reason` and
`decided_at` on each procedure, so a denial says what to fix.

This token is an unsigned local testing stub, not real authentication.

### Step 8 — Run the tests

```sh
.venv/bin/python -m pytest -q
```

## Ready for AWS, not deployed

This repository produces one container image that runs on ECS Fargate, App Runner
or `docker run` without changes. `deploy/aws.md` has the runbook, the environment
variables and the two known gaps to close before the first real deployment
(authentication is still the local stub, and webhook delivery is process-local).

```sh
docker build -t health-approval .
```

The app also applies its own schema now, so a deployed task needs no `psql`:

```sh
.venv/bin/python -m app.migrate                       # schema only
.venv/bin/python -m app.migrate --include-demo-data   # schema + demo rows
```
## Decisions and assumption

The workflow was specified: an office submits a request, a reviewer claims it, decides it, and the office is told. The brief said little about the edges of that workflow, and I had no prior experience on the medical side. Where it was silent, these are the calls I made. The reasoning is repeated in the code and in `deploy/aws.md`.

### Domain assumptions

- **CPT, HCPCS and ICD-10 were new to me.** I used AI to confirm what each code family is and the shape of a valid one, then wrote the formats and every rule by hand in `app/domain/validation.py`, with tests. The codes are checked for format only, not looked up: confirming that `97110` exists, or that a code is appropriate for a diagnosis, needs a licensed code set and a medical policy engine, which this service does not have.
- **CPT and HCPCS Level II only.** CPT is four digits plus a category character (`97110`); HCPCS is a letter plus four digits (`J9035`). Level I HCPCS is CPT, so the first pattern covers it. Codes are normalised to upper case.
- **One ICD-10-CM diagnosis per request, format-checked only** (`M54.50`). No secondary diagnoses, no ICD-10-PCS, no diagnosis-to-procedure pairing.
- **Units run from 1 to 30.** More than 30 units of one procedure is almost always a typo, so the API rejects it and tells the office to submit separate requests if the plan of care really needs more. The database only requires a positive number; the cap is a submission rule.
- **Viewing patient's coverage.** If an office wants to view the paitent's coverage how can they view it. A new endpoint can be created that pulls the details for the patient's coverage. Just in case they want to see if they the details before submitting.
- **Update an existing request.** What if there was a request submitted with an error. How is it edited?

### Product decisions

- **Reviewers pull from a queue; nothing is auto-assigned.** No routing by speciality or load. Once claimed, a request stays with that reviewer until they decide it or an admin reassigns it, and reviewers cannot release it. Claiming again as the same reviewer is idempotent; anyone else gets `409`.
- **A reviewer who treats the patient is excluded, not just warned.** "Treats" means a row in `reviewer_patients` linking that reviewer profile to that patient. The rule is enforced on every route into a request, with nothing to acknowledge and no way to override it:
  - `GET /reviewer/queue` filters those requests out, so the reviewer never sees them — they are absent, not shown greyed out or flagged as a conflict.
  - `POST /reviewer/requests/{id}/claim` returns `403` ("You treat this patient and must not review their request; another reviewer must decide it.").
  - `POST /reviewer/requests/{id}/decision` returns `403` as well, and the check runs at decision time, not only at claim time, so a treating relationship added after a claim still blocks the decision.
  - `POST /admin/requests/{id}/reassign` to that reviewer returns `422`, and the request keeps its current assignment.

  Another reviewer has to take the request; there is no self-review path. The demo data carries one such conflict (Morgan Physician treats Alex Example) so the rule has a case to fail on, and `GET /admin/reviewers` lists each reviewer's patients, which is where an admin sees why an assignment was refused.
- **Decisions are all-or-nothing and final.** One call decides every procedure; a missing, duplicated or foreign procedure id rejects the whole submission with every problem listed. There is no second reviewer, no peer review and no amendment — a decided request cannot be changed by anyone, including an admin.

### Technical decisions

- **FastAPI with synchronous psycopg 3 and a per-process pool.** Most of a request is one short database transaction, so async buys nothing and the synchronous code is easier to follow. The pool caps connections per task, and `/healthz` returns `503` when the database hop fails so the load balancer can pull the task.
- **The webhook never blocks or rolls back a decision.** The decision commits first, then the office is notified after the response: signed with the office's `webhook_secret` (HMAC-SHA256), retried on network errors, `429` and `5xx` but not other `4xx`, with every outcome written to the audit trail. Delivery runs in the API process, so a scale-in can lose one; the outbox fix is a known gap in `deploy/aws.md` rather than a silent risk.
- **One container image, no build step, all configuration from the environment.** That is what keeps ECS Fargate a reversible choice: the same image runs under `docker run`. `deploy/aws.md` holds the target, the runbook and the gaps to close before real patient data.
- **A local auth stub that cannot be deployed by accident.** The unsigned token is fine on a laptop and unacceptable in production, so the app refuses to start with `APP_ENV=production`.

The gaps I know about — real JWT verification, an outbox for webhooks, a lockfile, pagination on the queue and on the member list — are listed in `deploy/aws.md` and at the end of this file rather than hidden.

## How the code is laid out

The rules here move — the utilisation-management side changes its mind, and roles and surfaces come and go with it. The layout exists so those changes stay small.

```
app/
  main.py              wiring: routers, /healthz, the shared 422 envelope
  config.py            environment only (APP_ENV, AUTH_MODE)
  db.py                one connection pool per process
  migrate.py           python -m app.migrate
  auth.py              parses a token; knows no tables
  domain/
    access.py          who is calling, and may they use this surface
    validation.py      submission rules, and the error envelope they share
    review.py          queue, claim, reassign, decide, and the detail records
    admin.py           every request for an admin, and the reviewer directory
    member.py          a member's own requests, without the internal fields
    offices.py         an office's own requests, with the denial reasons
    audit.py           the append-only trail every rule writes to
    notifications.py   the office webhook, after the decision is committed
  requests/routes.py   provider offices: submit, and read their own back
  member/routes.py     members: their own requests and their decisions
  reviewer/routes.py   reviewers: queue, claim, decide
  admin/routes.py      admins: list, read, reassign, reviewer directory
```

The split is by who is calling, not by table. A surface is one package; the rules it shares with other surfaces live in `domain/` and know nothing about routers. `auth.py` only turns a bearer token into a subject and a role, checking the role against the four names the service defines. It deliberately does not look anything up in the database: keeping token parsing and account lookup separate is what lets real JWT verification replace the stub without touching every endpoint.

### One caller gate, in `app/domain/access.py`

Every endpoint needs the same two facts: which `users` row the token belongs to, and whether that row's stored role matches the surface being called. That used to be copied into each route module, so the next group the schema anticipates ("auditors next") would have meant a fourth copy of the same query. `require_caller()` now answers both, and each endpoint passes its own refusal message (`"Only reviewer callers may pick up requests"`) so the text still names the action that was refused rather than saying "forbidden".

The function checks the token's role against the endpoint *and* against the stored role, so a token cannot promote an account. It takes a connection rather than opening one: the lookup belongs in the same transaction as the work it guards.

### Response models read the record directly

Every read surface sets `model_config = ConfigDict(from_attributes=True)` and passes its domain record straight to Pydantic (`ClaimedRequest.model_validate(detail)`), so one dataclass backs both the SQL read and the JSON response.

- **Field names are the contract.** Records match their models by name, so a new field costs one migration column, one query line, one dataclass field and one model field — nothing positional to re-count, which is how the old row-index code went wrong.
- **Mismatches fail loudly.** A disagreement raises a `ValidationError`, which FastAPI returns as a `500` naming the field, before a response is built.
- **Two names are mapped once** in `review.py`: `diagnosis_icd10` is read as `diagnosis_code`, and `created_at` is aliased to `submitted_at`.
- **Optional vs required.** `assigned_reviewer_id` is optional on the admin detail model (nobody may have claimed yet) and required on the reviewer's `ClaimedRequest`.
- **One exception.** `SubmissionResponse` is built field by field from the `INSERT ... RETURNING` results, because there is no detail record yet and re-selecting the row would add a query for nothing.

### Domain modules raise the HTTP error themselves

`validation.py` and `review.py` raise `HTTPException` with the shared envelope instead of a private error type the routes translate. The rule is the only thing that knows which field to blame and what the office should do about it, so translating it two layers up would mean carrying that context along for no benefit. The trade-off is honest: those two modules import FastAPI, so they are not portable to a non-HTTP worker. Everything that has to run outside a request — the migration, the webhook delivery — lives outside them.

### `validation.py` is one long file on purpose

It is long because the rules are dense: every rejection, its field, its stable code and its wording. Splitting it by code family would cut one submission's single answer into several modules, while what the office sees is one envelope listing everything at once. A rule that is hard to find is worse than a module that is long, and `FIELD_HINTS` keeps the per-field wording together.

## How I used AI

The requirements were clear on the business side but not on the medical side: I did not know what CPT, HCPCS Level II or ICD-10 codes were, or how they are written. So the first job was research. I used AI to explain the three code sets, establish their shapes — four digits plus a check character for CPT, a letter and four digits for HCPCS, a letter, a digit and up to four more characters (optionally after a decimal point) for ICD-10-CM — and confirm what a prior authorisation request would realistically carry. That research is what the validation in `app/domain/validation.py` rests on, and it is deliberately format-only: a licensed code set and a medical-policy engine are out of scope.

My Python is not strong, so I did not try to build the service in one pass. I broke it into small, self-contained tasks, one per feature, and wrote down what each piece had to do before starting it. The tables came first: users and their offices, requests with their procedure and diagnosis lines, the review state, and the audit trail. I had AI review that schema as a second pair of eyes, then weighed what came back instead of applying all of it. The append-only and finality triggers and the requirement for an actor on decided rows stayed; other suggestions added machinery this exercise did not need, so I left them out.

Then I took the endpoints one at a time, each prompt carrying the requirement, the tables it touches, the fields it accepts, who may call it and how it should fail. I read every result against the requirement, ran it, and fixed what did not hold — the error envelope, the claim and reassign rules and the rejection paths all changed at least once that way. The migrations, the demo data and the tests were built the same way, in the same small steps.

Wasn't sure about the identity and prompted it which provided me an interesting idea how to save the name with the role for example: demo:member:sam or demo:office:submitter. Each request it would take that identity and validate it.
