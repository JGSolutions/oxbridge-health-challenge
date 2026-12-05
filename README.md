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

Leave it running. Open `http://127.0.0.1:8000/docs` — interactive OpenAPI docs, and
the easiest way to try every endpoint. There is no "list all requests" endpoint:
`/authorization-requests` is POST-only, and the only read endpoint is the reviewer
queue.

Requests need a demo bearer token in the form `<identity_subject>|<role>`, where
the role is one of `provider`, `member`, `reviewer`, `admin`, for example:

```sh
curl http://127.0.0.1:8000/healthz

curl http://127.0.0.1:8000/reviewer/queue \
  -H 'Authorization: Bearer demo:reviewer:taylor|reviewer'
```

This token is an unsigned local testing stub, not real authentication.

### Step 8 — (Optional) grant the runtime app role

Only if the API runs as the separate `health_approval_app` login, apply the third migration as the database owner:

```sh
psql -v ON_ERROR_STOP=1 -d health_approval -f migrations/003_grant_app_privileges.sql
```

### Step 9 — Run the tests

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
