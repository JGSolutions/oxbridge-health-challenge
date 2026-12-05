# Deploying Health Approval to AWS

Nothing here has been deployed. This is the runbook for the moment you decide
to, plus the reasons behind the choices.

## Target: one container image on ECS Fargate, RDS for PostgreSQL

The repository now produces a single artifact — the `Dockerfile` — which is what
makes the target a reversible choice. It runs unchanged on ECS Fargate, App
Runner, EKS, or `docker run` on your laptop, so picking Fargate commits you to
nothing but a run command.

Fargate over the alternatives, for this app:

- The decision webhook still runs as a FastAPI background task after the
  response (see *Known gaps*). Lambda freezes the invocation as soon as the
  response is returned, so those deliveries would be lost silently.
- Every request opens a database transaction against PostgreSQL. Lambda would
  need RDS Proxy in front just to keep connection churn survivable.
- The app has no build step, no cold-start sensitivity to optimise for, and
  little traffic — the scale-to-zero benefit of Lambda buys nothing here,
  while its operational surprises cost.

App Runner is the lowest-effort option if you would rather not write a task
definition, and the same image works there. It gives you much less control over
ingress and networking, which matters more for patient data than for a typical
web app. EKS is not worth a control plane for one service.

Rough monthly floor with light traffic: about $15 for a 0.25 vCPU / 0.5 GB
task, $15–30 for a `db.t4g.micro` (single-AZ, RDS), and $18 for an ALB.

## Runbook

1. **Build and push the image**

   ```sh
   aws ecr create-repository --repository-name health-approval
   aws ecr get-login-password | docker login --username AWS --password-stdin <acct>.dkr.ecr.<region>.amazonaws.com
   docker build -t health-approval .
   docker tag health-approval:latest <acct>.dkr.ecr.<region>.amazonaws.com/health-approval:latest
   docker push <acct>.dkr.ecr.<region>.amazonaws.com/health-approval:latest
   ```

   Test it before pushing: `docker run --rm -e DATABASE_DSN=... -p 8000:8000 health-approval`,
   then `curl localhost:8000/healthz`.

2. **RDS for PostgreSQL** in private subnets, not publicly accessible, storage
   encrypted with KMS, `rds.force_ssl=1` set. Note the endpoint.

3. **Secrets Manager** for the connection string, as a full DSN:

   ```
   postgresql://health_approval_app:<password>@<endpoint>:5432/health_approval?sslmode=require
   ```

   `sslmode=require` is not optional: RDS rejects unencrypted connections once
   `force_ssl` is on.

4. **Create the runtime login, then apply the schema.** On a fresh instance the
   grant migration fails until the login it grants to exists, so create it
   first, as the RDS master user:

   ```sh
   psql -h <endpoint> -U <master> -d postgres -c \
     "CREATE ROLE health_approval_app LOGIN PASSWORD '<password>';"
   ```

   Create the database as `health_approval`: `003_grant_app_privileges.sql`
   names that database explicitly in its `GRANT CONNECT`.

   Then apply the schema once, as a one-off ECS task using the same image with
   its command overridden:

   ```
   python -m app.migrate
   ```

   That runs `001_schema.sql` and `003_grant_app_privileges.sql`, recording each
   in `schema_migrations` so a re-run is a no-op. Do **not** pass
   `--include-demo-data`: that seed is for a laptop. Run it as the owner role,
   because `001` creates triggers and functions.

   The API then runs as `health_approval_app`, which does not own the tables and
   so cannot rewrite its own audit trail.

5. **Task definition** essentials:

   | Setting | Value |
   | --- | --- |
   | Port | `8000` |
   | Command | image default (`uvicorn app.main:app --host 0.0.0.0 --port 8000`) |
   | `APP_ENV` | `production` — disables `/docs`, `/redoc`, `/openapi.json` |
   | `DATABASE_DSN` | from Secrets Manager, injected as `secrets[].valueFrom` |
   | `DATABASE_POOL_MAX_SIZE` | `10` per task; tasks × this must stay under `max_connections` |
   | `DATABASE_CONNECT_TIMEOUT_SECONDS` | `10` (rides out a Multi-AZ failover) |
   | `stopTimeout` | `30`, so an in-flight webhook task can finish |

6. **ALB target group**: health check path `/healthz`, which returns 503 when
   the database hop fails. Keep the ALB public only behind WAF; if this stays a
   demo, make it internal and reach it over VPN instead.

## Configuration

Every setting is read from the environment; nothing is read from a file
(``.env`` is a local convenience only and is excluded from the image).

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_DSN` | `dbname=health_approval` | libpq connection string |
| `DATABASE_POOL_MIN_SIZE` | `1` | idle connections kept per task |
| `DATABASE_POOL_MAX_SIZE` | `10` | concurrent connections per task |
| `DATABASE_CONNECT_TIMEOUT_SECONDS` | `10` | TCP/auth timeout per new connection |
| `APP_ENV` | `development` | `production` hides the API docs |
| `AUTH_MODE` | `dev-stub` | the only mode implemented; see below |

## Known gaps, in priority order

1. **Authentication is a stub.** `app/auth.py` accepts an unsigned
   `<identity_subject>|<role>` token, so any caller can claim `admin`. The app
   now refuses to start with `APP_ENV=production`, which turns a silent
   exposure into a loud failure. Before the first deploy, replace
   `get_identity` with JWT verification against your identity service (Cognito
   user pool, or any OIDC issuer), then retire the interlock. The user lookup
   and role check already in place stay as they are.
2. **Webhook delivery is process-local.** `notifications.notify_office` runs via
   FastAPI `BackgroundTasks` after the response. On one long-lived task with
   `stopTimeout` this is adequate; a scale-in during delivery loses that
   delivery, and only the audit row would be missing — silently. The durable
   fix is an outbox: insert a `decision_outbox` row in the same transaction as
   the decision, and have a small worker (SQS consumer or an
   EventBridge-scheduled poller) do the POST and the
   `request.notification_sent` / `..._failed` audit write, reusing
   `post_with_retries` and `delivery_headers` unchanged.
3. **No lockfile.** `pyproject.toml` pins ranges, so two builds a month apart can
   differ. Freeze a lock (`uv lock` or `pip freeze`) and install from it in the
   image before the first real deploy.
4. **`tests/conftest.py` shells out to `psql`** and needs a reachable
   PostgreSQL, so CI needs a service container. The app itself no longer needs
   client tools, only the tests do.
5. **HIPAA floor**, if this ever carries real patient data: a signed BAA for
   each service used, CloudTrail and VPC flow logs enabled, log retention set
   deliberately, no PHI in logs (current log lines carry ids only — keep it
   that way), and Secrets Manager rotation for the database password.
